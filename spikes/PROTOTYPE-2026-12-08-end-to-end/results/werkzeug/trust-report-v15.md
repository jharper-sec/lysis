# Trust report (VER-9)

```
{"tool": "lysis-e2e-prototype", "tier": "default", "python": "CPython 3.14 (Homebrew framework build)", "platform": "Darwin 27.2.0 arm64", "seed": 1, "sample": null}
```

## Verdicts

| verdict | n |
|---|---|
| killed (assertion) | 740 |
| killed (exception) | 731 |
| survived | 513 |
| no coverage | 482 |
| killed (collection) | 36 |
| not activated | 29 |
| unviable | 23 |
| timeout | 11 |

Score: {'detected': 1541, 'survived': 513, 'mutation_score': 0.7502}
Gates: {'crashes_or_tool_errors': 0, 'suspect': 0, 'fail_run': False}

## By path

| path / verdict | n |
|---|---|
| fresh / killed (assertion) | 83 |
| fresh / killed (collection) | 36 |
| fresh / killed (exception) | 70 |
| fresh / no coverage | 14 |
| fresh / not activated | 3 |
| fresh / survived | 190 |
| fresh / timeout | 1 |
| fresh / unviable | 23 |
| none / no coverage | 468 |
| warm / killed (assertion) | 655 |
| warm / killed (exception) | 659 |
| warm / survived | 322 |
| warm->fresh / killed (assertion) | 2 |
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
 "fresh_startup_s": 0.21
}
```

## EXE-1 routing

- body point routed fresh: body point runs during collection: 75

## INS-6

- closures created under a mutant and reverted: 358
- generators created under a mutant alive at the boundary: 9

## INS-6 swap reach

- direct: 1595
- enclosing: 70

## PERF-1

- mutants with unraisable exceptions at the boundary: 30
- warm workers started: 16

## PERF-2

- body points covered only through their statement's first line: 15

## PERF-7 selection

- selected subset: 345

## VER-10 escalation outcomes

- not activated -> not activated: 26
- timeout -> timeout: 10
- not activated -> killed (exception): 2
- tool error (exit 3) -> killed (assertion): 2
- not activated -> survived: 1

## VER-10 escalations

- not activated: 29
- timeout: 10
- tool error (exit 3): 2

## VER-3

- fresh no-mutant confirmation runs: 133
- fresh confirmations served from cache: 24

## VER-4

- confirmed survived: 128

## VER-8

- timeouts re-confirmed: 11
- confirmed: 11

## perf7

```
{
 "import_time_mutants": 345,
 "whole_suite_fallbacks": 0,
 "median_selected": 95,
 "mean_fraction": 0.109,
 "empty_selections": 19
}
```

## boundary_gc_ms

```
{
 "median": 0.826,
 "p95": 3.047
}
```

## swap_ms

```
{
 "median": 4.167,
 "p95": 9.612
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
 "total_s": 407.2,
 "execute_s": 72.2,
 "coverage_s": 3.1
}
```
