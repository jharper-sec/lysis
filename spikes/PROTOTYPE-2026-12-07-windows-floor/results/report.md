# Windows-floor spike: results

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Sampled import-time mutants | 63 | 63 | 25 | 62 |
| G verdicts (import-time spike, whole suite) | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 18, killed 7 | survived 47, killed 15 |
| F verdicts (S2, suite order, no stop) | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 13, killed 8, no coverage 4 | survived 47, killed 15 |
| Fc verdicts (S2, suite order, no stop) | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 13, killed 8, no coverage 4 | survived 47, killed 15 |
| R verdicts (S2, suite order, no stop) | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 13, killed 8, no coverage 4 | survived 47, killed 15 |
| Fc vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 21/21 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| R vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 21/21 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| F vs G: detection differs | 0 | 0 | 1 | 0 |
| Timeouts re-run (VER-8): F / Fc / R | 0 / 0 / 0 | 3 / 3 / 1 | 0 / 0 / 0 | 0 / 0 / 0 |
| R canaries (whole suite, no mutant, after the worker's share): outcome diffs | 0 after 18, 0 after 18, 0 after 18, 0 after 17 | 0 after 18, 0 after 16, 0 after 18, 0 after 17 | 0 after 8, 0 after 7, 0 after 7, 0 after 7 | 0 after 18, 0 after 18, 0 after 17, 0 after 17 |
| R worker restarts (timeouts / crashes) | 0 | 1 | 0 | 0 |
| Whole-suite collection, no test: F / Fc cold / Fc warm (s) | 4.66 / 7.88 / 1.50 | 4.01 / 12.85 / 1.86 | 7.19 / 15.16 / 2.40 | 2.64 / 8.43 / 5.18 |
| Cache: .pyc files, MB; .pyc in the project tree | 419, 9.5; 0 | 430, 9.6; 0 | 431, 10.3; 0 | 297, 6.9; 0 |
| Null run, whole suite: F / Fc / R1 / R2 wall (s) | 18.2 / 15.4 / 14.8 / 11.2 | 47.0 / 40.7 / 44.8 / 34.6 | 107.3 / 112.2 / 110.5 / 135.5 | 47.1 / 37.1 / 44.1 / 37.3 |
| Null run, whole suite: F / Fc / R1 / R2 ready (s) | 5.70 / 2.11 / 1.25 / 0.76 | 4.70 / 2.10 / 1.33 / 0.93 | 6.93 / 4.38 / 2.90 / 0.95 | 2.76 / 1.24 / 0.68 / 0.38 |
| Null run outcome diffs vs import-time null: F / Fc / R1 / R2 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |
| R per session: kept-module attributes rebound (restored) | _pytest.doctest.CHECKER_CLASS, sys.displayhook, tempfile._name_sequence, tempfile.tempdir, uuid._node | _hypothesis_globals.in_initialization, hypothesis.core.running_under_pytest, tempfile._name_sequence, tempfile.tempdir | tempfile._name_sequence, tempfile.tempdir | tempfile._name_sequence, tempfile.tempdir |
| R per session: snapshot + purge/restore (ms) | 12 + 52 | 5 + 318 | 5 + 147 | 5 + 173 |

Quiet machine (`timing`: stop at first failure, pool 2, F / Fc / R interleaved):

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Mutants timed | 12 | 12 | 12 | 12 |
| F / Fc / R: request to first test, median (s) | 4.17 / 1.67 / 0.52 | 3.70 / 2.14 / 0.77 | 6.54 / 2.85 / 1.27 | 2.40 / 1.24 / 0.19 |
| F / Fc / R: wall per mutant, mean (s) | 5.11 / 2.72 / 1.70 | 12.38 / 9.75 / 7.62 | 83.75 / 79.10 / 79.56 | 20.50 / 19.19 / 18.07 |
| F / Fc / R: wall per mutant, median (s) | 5.03 / 2.52 / 1.42 | 6.21 / 3.62 / 1.46 | 107.15 / 101.92 / 102.52 | 21.50 / 20.76 / 19.98 |
| F / Fc / R: worker CPU per mutant, mean (s) | 4.80 / 2.35 / 1.60 | 11.67 / 8.79 / 7.29 | 81.47 / 76.54 / 77.42 | 19.72 / 18.18 / 17.51 |
| F / Fc / R: test loop, median (s) | 0.54 / 0.55 / 0.46 | 0.55 / 0.44 / 0.43 | 100.55 / 99.09 / 100.55 | 19.24 / 19.53 / 19.60 |
| Speed-up per mutant (mean wall): Fc / R vs F | 1.88× / 3.01× | 1.27× / 1.63× | 1.06× / 1.05× | 1.07× / 1.13× |
| F marks, median (s): interpreter / sessionstart / collection / ready | 0.19 / 1.87 / 1.89 / 4.17 | 0.27 / 2.04 / 2.05 / 3.70 | 0.28 / 2.83 / 2.85 / 6.54 | 0.19 / 1.70 / 1.71 / 2.40 |
| Fc marks, median (s) | 0.20 / 0.93 / 0.95 / 1.67 | 0.28 / 1.12 / 1.14 / 2.14 | 0.27 / 1.75 / 1.76 / 2.85 | 0.19 / 0.80 / 0.82 / 1.24 |
| R marks, median (s), from request | — / 0.03 / 0.03 / 0.52 | — / 0.04 / 0.04 / 0.77 | — / 0.31 / 0.34 / 1.27 | — / 0.02 / 0.03 / 0.19 |
| Timing verdicts equal across F / Fc / R | 12/12 | 12/12 | 12/12 | 12/12 |

Import time, whole-suite collection, self time by origin (ms; `-X importtime`):

- werkzeug: F {'lysis': 17, 'project': 333, 'pytest': 833, 'stdlib': 983, 'third-party': 64} · Fc {'lysis': 8, 'project': 122, 'pytest': 252, 'stdlib': 519, 'third-party': 39}
- dateutil: F {'lysis': 17, 'project': 87, 'pytest': 866, 'stdlib': 804, 'tests': 6, 'third-party': 1545} · Fc {'lysis': 8, 'project': 30, 'pytest': 241, 'stdlib': 468, 'tests': 3, 'third-party': 533}
- pint: F {'lysis': 17, 'project': 590, 'pytest': 872, 'stdlib': 969, 'third-party': 432} · Fc {'lysis': 8, 'project': 142, 'pytest': 197, 'stdlib': 397, 'third-party': 194}
- more-itertools: F {'lysis': 17, 'project': 71, 'pytest': 860, 'stdlib': 853, 'third-party': 6} · Fc {'lysis': 8, 'project': 9, 'pytest': 248, 'stdlib': 421, 'third-party': 4}

Disagreements with F (agree phase):

None: every Fc and R run matched F in verdict, per-test outcomes, collected tests and probe hits (R with purge v2; v1's werkzeug runs are in `agree-R-purge-v1.json`).
