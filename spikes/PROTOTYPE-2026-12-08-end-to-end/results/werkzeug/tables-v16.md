## werkzeug -v16

agreement with oracle: 2565/2565 (100.0 %); table {'lysis detected / oracle detected': 1544, 'lysis undetected / oracle undetected': 1021}

| per-mutant wall (s) | n | median | p95 |
|---|---|---|---|
| warm (in worker) | 1667 | 0.022 | 0.079 |
| fresh, import-time (PERF-7 selection) | 345 | 0.279 | 1.825 |
| fresh, body point reached at collection/session | 75 | 0.316 | 1.958 |
| fresh, escalation | 40 | 0.186 | 5.581 |
| oracle (whole suite, plain source) | 2565 | 5.54 | 6.95 |

tests run per warm mutant: median 1; import-time selection: median 99 of 955 ({'import_time_mutants': 345, 'whole_suite_fallbacks': 0, 'median_selected': 99, 'mean_fraction': 0.119, 'empty_selections': 21})

lysis total {'total_s': 378.7, 'execute_s': 75.8, 'coverage_s': 3.08} vs oracle 1850 s (8 workers)

verdicts: {'no coverage': 480, 'killed (exception)': 732, 'killed (assertion)': 741, 'survived': 507, 'not activated': 34, 'unviable': 23, 'killed (collection)': 38, 'timeout': 10}

exact pairs (lysis, oracle):
  ['killed (assertion)', 'killed'] : 739
  ['killed (exception)', 'killed'] : 725
  ['survived', 'survived'] : 507
  ['no coverage', 'survived'] : 480
  ['killed (collection)', 'killed (collection)'] : 38
  ['not activated', 'survived'] : 34
  ['unviable', 'killed (collection)'] : 23
  ['timeout', 'timeout'] : 10
  ['killed (exception)', 'timeout'] : 7
  ['killed (assertion)', 'timeout'] : 2
