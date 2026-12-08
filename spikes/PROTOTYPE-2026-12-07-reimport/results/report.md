# Re-import spike: generated report

## Eligibility: consecutive whole-suite no-mutant sessions in one worker (`rnull`)

Per variant: tests whose outcome differs from the fresh reference in sessions 1..k-1 (session 0 is a first session, like a fresh interpreter), collection equal, private MB after each session.

| project | variant | outcome diffs per later session | collected equal | tool error | private MB |
|---|---|---|---|---|---|
| drf | R13 | 1664, 1664 | False | 2 | 104.8 → 104.9 → 104.9 |
| drf | R13c | 1664, 1664 | False | 2 | 105.8 → 105.9 → 105.9 |
| drf | Rall | 0, 0 | True | 0 | 104.9 → 157.4 → 213.8 |
| drf | Rsite | 0, 0 | True | 0 | 105.7 → 147.6 → 191.7 |
| dot | R13 | 160, 164 | True | 0 | 101.3 → 138.6 → 143.7 |
| dot | R13c | 93, 93 | True | 0 | 104.8 → 141.8 → 145.8 |
| dot | Rall | 68, 68 | True | 0 | 104.4 → 168.2 → 228.1 |
| dot | Rsite | 0, 0 | True | 0 | 100.6 → 144.6 → 190.9 |
| star | R13 | 19, 19 | False | 0 | 81.2 → 104.4 → 122.3 |
| star | R13c | 0, 0 | True | 0 | 81.0 → 104.1 → 122.5 |
| star | Rall | 19, 19 | False | 0 | 81.4 → 119.8 → 161.3 |
| star | Rsite | 0, 0 | True | 0 | 81.3 → 113.1 → 137.0 |
| werkzeug | R13 | 0, 0 | True | 0 | 82.9 → 86.8 → 91.1 |
| werkzeug | R13c | 0, 0 | True | 0 | 83.8 → 88.0 → 89.3 |
| werkzeug | Rall | 1, 1 | True | 0 | 83.7 → 91.2 → 93.6 |
| werkzeug | Rsite | 0, 0 | True | 0 | 84.5 → 88.1 → 89.6 |
| cloudpickle | R13 | 0, 0 | True | 0 | 52.8 → 55.7 → 59.1 |
| cloudpickle | R13c | 0, 0 | True | 0 | 54.3 → 56.8 → 58.5 |
| cloudpickle | Rall | 0, 0 | True | 0 | 51.8 → 60.0 → 64.7 |
| cloudpickle | Rsite | 0, 0 | True | 0 | 53.8 → 56.5 → 58.8 |
| pebble | R13 | 4, 3 | True | 0 | 36.1 → 41.7 → 48.2 |
| pebble | R13c | 3, 1 | True | 0 | 36.8 → 43.6 → 49.8 |
| pebble | Rall | 4, 3 | True | 0 | 35.9 → 46.0 → 57.1 |
| pebble | Rsite | 3, 3 | True | 0 | 37.7 → 44.4 → 49.1 |

## Agreement with the fresh path (`agree` + `analyze`)

### drf

87 sampled import-time mutants (36 with a non-empty selection); suite 1664 tests; Fc verdicts {'killed': 12, 'not activated': 1, 'survived': 22, 'unviable': 1}; Fc mean wall 17.21 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13 | {'tool error': 36} | {'not clean': 36} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (8) | 0.21 | [82.2, 82.5, 82.3, 82.3] | [0, 0, 0, 0] |
| Rall | {'killed': 12, 'not activated': 1, 'survived': 22, 'unviable': 1} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (0) | 14.34 | [734.5, 719.2, 614.0, 889.8] | [0, 0, 0, 0] |
| Rsite | {'killed': 12, 'not activated': 1, 'survived': 22, 'unviable': 1} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (0) | 25.47 | [588.0, 579.7, 505.0, 730.2] | [0, 0, 0, 0] |

Quiet machine (stop at first failure): Fc: wall mean 12.367 s, median 9.933 s, first test 4.687 s, CPU 10.789 s; Rsite: wall mean 12.461 s, median 10.065 s, first test 2.875 s, CPU 11.519 s

### dot

42 sampled import-time mutants (22 with a non-empty selection); suite 1186 tests; Fc verdicts {'crashed': 5, 'killed': 5, 'survived': 12}; Fc mean wall 54.85 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13 | {'killed': 17, 'unviable': 5} | {'VER-3 suspect': 16, 'canary': 6} | 12 | 0 | 5 / 0 / 0 | 16 | 12 | 8 (8) | 71.51 | [147.4, 134.0, 134.0] | [0, 0, 0, 0] |
| R13c | {'killed': 17, 'unviable': 5} | {'VER-3 suspect': 15, 'canary': 7} | 12 | 0 | 5 / 0 / 0 | 15 | 12 | 8 (8) | 78.01 | [140.6, 134.4, 134.1] | [0, 0, 0, 0] |
| Rsite | {'crashed': 5, 'killed': 5, 'survived': 12} | {'not clean': 5} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (0) | 69.53 | [425.8, 428.0, 321.0, 441.1] | [0, 0, 0, 0] |

Quiet machine (stop at first failure): Fc: wall mean 39.133 s, median 43.455 s, first test 4.984 s, CPU 35.911 s; Rsite: wall mean 30.142 s, median 34.288 s, first test 3.813 s, CPU 27.701 s

### star

42 sampled import-time mutants (25 with a non-empty selection); suite 1358 tests; Fc verdicts {'killed': 10, 'survived': 15}; Fc mean wall 29.38 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13 | {'killed': 7, 'survived': 10, 'unviable': 8} | {'VER-3 suspect': 1, 'canary': 14} | 5 | 0 | 0 / 0 / 0 | 1 | 1 | 8 (8) | 22.96 | [97.4, 107.9, 88.6, 103.4] | [2, 2, 2, 2] |
| R13c | {'killed': 10, 'survived': 15} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (0) | 24.64 | [103.5, 126.5, 128.1, 134.5] | [2, 1, 2, 2] |
| Rsite | {'killed': 10, 'survived': 15} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 8 (0) | 37.14 | [138.5, 132.4, 134.9, 128.0] | [2, 2, 2, 2] |

Quiet machine (stop at first failure): Fc: wall mean 13.302 s, median 12.916 s, first test 2.982 s, CPU 10.82 s; R13c: wall mean 11.338 s, median 10.41 s, first test 0.971 s, CPU 9.531 s; Rsite: wall mean 12.097 s, median 11.58 s, first test 1.651 s, CPU 10.123 s

### werkzeug

43 sampled import-time mutants (41 with a non-empty selection); suite 981 tests; Fc verdicts {'killed': 6, 'killed (collection)': 6, 'survived': 25, 'unviable': 4}; Fc mean wall 14.02 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13 | {'killed': 6, 'killed (collection)': 6, 'survived': 25, 'unviable': 4} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 12 (0) | 10.94 | [104.0, 104.4, 104.1, 106.5] | [0, 0, 0, 0] |
| R13c | {'killed': 6, 'killed (collection)': 6, 'survived': 25, 'unviable': 4} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 12 (0) | 10.07 | [98.3, 93.3, 100.5, 99.4] | [0, 0, 0, 0] |
| Rsite | {'killed': 6, 'killed (collection)': 6, 'survived': 25, 'unviable': 4} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 12 (0) | 12.19 | [94.2, 94.2, 99.8, 99.6] | [0, 0, 0, 0] |

Quiet machine (stop at first failure): Fc: wall mean 4.981 s, median 2.609 s, first test 1.477 s, CPU 1.98 s; R13c: wall mean 4.067 s, median 1.456 s, first test 0.345 s, CPU 1.387 s; Rsite: wall mean 3.945 s, median 1.198 s, first test 0.35 s, CPU 1.319 s

### cloudpickle

9 sampled import-time mutants (9 with a non-empty selection); suite 274 tests; Fc verdicts {'killed': 1, 'survived': 7, 'unviable': 1}; Fc mean wall 177.4 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13 | {'killed': 1, 'survived': 7, 'unviable': 1} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 4 (0) | 184.75 | [61.6, 60.3, 62.1, 58.0] | [8, 6, 4, 4] |
| R13c | {'killed': 1, 'survived': 7, 'unviable': 1} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 4 (0) | 222.86 | [59.2, 57.7, 64.3, 59.1] | [8, 6, 4, 4] |
| Rsite | {'killed': 1, 'survived': 7, 'unviable': 1} | {} | 0 | 0 | 0 / 0 / 0 | 0 | 0 | 4 (0) | 258.11 | [60.1, 59.9, 62.8, 57.4] | [8, 6, 4, 4] |

Quiet machine (stop at first failure): Fc: wall mean 37.868 s, median 44.631 s, first test 1.2 s, CPU 7.592 s; R13c: wall mean 36.715 s, median 44.485 s, first test 0.151 s, CPU 6.828 s

### pebble

16 sampled import-time mutants (15 with a non-empty selection); suite 423 tests; Fc verdicts {'killed': 11, 'timeout': 4}; Fc mean wall 616.29 s (under load).

| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | canaries (failed) | mean wall s | MB at end | threads at end |
|---|---|---|---|---|---|---|---|---|---|---|---|
| R13c | {'killed': 10, 'timeout': 5} | {'VER-3 suspect': 8, 'not clean': 5} | 0 | 0 | 6 / 0 / 0 | 8 | 0 | 4 (3) | 640.57 | [40.2, 39.1, 288.4, 69.9] | [13, 13, 30, 30] |

## Hundreds of sessions in one worker (`long`)

- **drf Rsite**: 60 sessions, 1 with an outcome differing from Fc, restarts 1; private MB 140.0 → 453.2 (peak 1843.2); threads 1 → 1; purge 0.7466 → 3.9088 s (max 17.5199); statuses ['ok', 'timeout']; canaries 3/3 clean.
- **star R13c**: 200 sessions, 0 with an outcome differing from Fc, restarts 0; private MB 73.1 → 119.0 (peak 120.2); threads 3 → 2; purge 0.2601 → 0.4429 s (max 2.2616); statuses ['ok']; canaries 8/8 clean.
- **werkzeug R13c**: 300 sessions, 0 with an outcome differing from Fc, restarts 0; private MB 57.0 → 120.9 (peak 121.4); threads 1 → 1; purge 0.205 → 0.4481 s (max 1.3956); statuses ['ok']; canaries 12/12 clean.
