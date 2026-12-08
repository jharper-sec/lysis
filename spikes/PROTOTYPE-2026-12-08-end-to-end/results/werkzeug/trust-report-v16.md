# Trust report (VER-9)

```
{"tool": "lysis-e2e-prototype", "tier": "default", "python": "CPython 3.14 (Homebrew framework build)", "platform": "Darwin 27.2.0 arm64", "seed": 1, "sample": null}
```

## Verdicts

| verdict | n |
|---|---|
| killed (assertion) | 741 |
| killed (exception) | 732 |
| survived | 507 |
| no coverage | 480 |
| killed (collection) | 38 |
| not activated | 34 |
| unviable | 23 |
| timeout | 10 |

Score: {'detected': 1544, 'survived': 507, 'mutation_score': 0.7528}
Gates: {'crashes_or_tool_errors': 0, 'suspect': 0, 'fail_run': False}

## By path

| path / verdict | n |
|---|---|
| fresh / killed (assertion) | 83 |
| fresh / killed (collection) | 38 |
| fresh / killed (exception) | 71 |
| fresh / no coverage | 12 |
| fresh / not activated | 8 |
| fresh / survived | 185 |
| fresh / unviable | 23 |
| none / no coverage | 468 |
| warm / killed (assertion) | 657 |
| warm / killed (exception) | 659 |
| warm / survived | 321 |
| warm->fresh / killed (assertion) | 1 |
| warm->fresh / killed (exception) | 2 |
| warm->fresh / not activated | 26 |
| warm->fresh / survived | 1 |
| warm->fresh / timeout | 10 |

## Baseline (VER-7)

```
{
 "tests": 956,
 "passing": 955,
 "flaky": [],
 "nonrerunnable": [],
 "order_safe": false,
 "order_unsafe_tests": [
  "tests/test_datastructures.py::TestFileStorage::test_bytes_proper_sentinel[data0]",
  "tests/test_datastructures.py::TestFileStorage::test_bytes_proper_sentinel[data1]",
  "tests/test_local.py::test_proxy_wrapped"
 ],
 "warmup": {
  "fixtures": [
   "tmp_path_factory"
  ],
  "not_set_up": [],
  "tests_run": 1
 },
 "fresh_startup_s": 0.184
}
```

## EXE-1 routing

- body point routed fresh: body point runs during collection; selected: 75

## INS-6

- closures created under a mutant and reverted: 360
- generators created under a mutant alive at the boundary: 9

## INS-6 swap reach

- direct: 1596
- enclosing: 71

## PERF-1

- mutants with unraisable exceptions at the boundary: 30
- warm workers started: 15

## PERF-1 recycles

- kill not confirmed in place (state may be contaminated): 1

## PERF-2

- body points covered only through their statement's first line: 15

## PERF-7 selection

- selected subset: 345

## VER-1 (v16)

- mutated module not loaded by the suite: no up-front import: 7

## VER-10 escalation outcomes

- not activated -> not activated: 26
- timeout -> timeout: 10
- not activated -> killed (exception): 2
- suspect -> survived: 1
- not activated -> killed (assertion): 1

## VER-10 escalations

- not activated: 29
- timeout: 10
- suspect: 1

## VER-3

- fresh no-mutant confirmation runs: 138
- fresh confirmations served from cache: 19

## VER-4

- confirmed survived: 127

## VER-8

- timeouts re-confirmed: 10
- confirmed: 10

## perf7

```
{
 "import_time_mutants": 345,
 "whole_suite_fallbacks": 0,
 "median_selected": 99,
 "mean_fraction": 0.119,
 "empty_selections": 21
}
```

## boundary_gc_ms

```
{
 "median": 0.776,
 "p95": 3.115
}
```

## swap_ms

```
{
 "median": 4.154,
 "p95": 9.722
}
```

## resource_monitor_waits

```
1
```

## containment

```
"process group per worker (EXE-7 degraded mode; responsibility reaper not built here)"
```

## crash_ports

```
"nulled"
```

## tree

```
{
 "before": [
  "a3ed634b20fee21768c31c586222004440aa36a0f5a8588ec2ae87d0b8e82654",
  291
 ],
 "after": [
  "a3ed634b20fee21768c31c586222004440aa36a0f5a8588ec2ae87d0b8e82654",
  291
 ],
 "identical": true
}
```

## timing

```
{
 "total_s": 378.7,
 "execute_s": 75.8,
 "coverage_s": 3.08
}
```
