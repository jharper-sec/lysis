## werkzeug -v15

agreement with oracle: 2560/2565 (99.8 %); table {'lysis detected / oracle detected': 1540, 'lysis detected / oracle undetected': 1, 'lysis undetected / oracle detected': 4, 'lysis undetected / oracle undetected': 1020}

| per-mutant wall (s) | n | median | p95 |
|---|---|---|---|
| warm (in worker) | 1665 | 0.023 | 0.079 |
| fresh, import-time (PERF-7 selection) | 345 | 0.283 | 0.574 |
| fresh, body point reached at collection/session | 75 | 0.323 | 0.474 |
| fresh, escalation | 41 | 0.199 | 5.656 |
| oracle (whole suite, plain source) | 2565 | 5.54 | 6.95 |

tests run per warm mutant: median 1; import-time selection: median 95 of 955 ({'import_time_mutants': 345, 'whole_suite_fallbacks': 0, 'median_selected': 95, 'mean_fraction': 0.109, 'empty_selections': 19})

lysis total {'total_s': 407.2, 'execute_s': 72.2, 'coverage_s': 3.1} vs oracle 1850 s (8 workers)

verdicts: {'no coverage': 482, 'killed (exception)': 731, 'killed (assertion)': 740, 'survived': 513, 'not activated': 29, 'unviable': 23, 'killed (collection)': 36, 'timeout': 11}

exact pairs (lysis, oracle):
  ['killed (assertion)', 'killed'] : 738
  ['killed (exception)', 'killed'] : 724
  ['survived', 'survived'] : 510
  ['no coverage', 'survived'] : 481
  ['killed (collection)', 'killed (collection)'] : 36
  ['not activated', 'survived'] : 29
  ['unviable', 'killed (collection)'] : 23
  ['timeout', 'timeout'] : 10
  ['killed (exception)', 'timeout'] : 7
  ['survived', 'killed'] : 2
  ['killed (assertion)', 'timeout'] : 2
  ['survived', 'killed (collection)'] : 1
  ['no coverage', 'killed (collection)'] : 1
  ['timeout', 'survived'] : 1
