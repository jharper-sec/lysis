| | werkzeug | dateutil | pint | mit |
|---|---|---|---|---|
| Tests (suite order null run, wall / ready) | 956 (16 s / 4.7 s) | 5318 (38 s / 3.9 s) | 2690 (144 s / 6.4 s) | 765 (41 s / 2.4 s) |
| Fastest-first null run: wall, order-safe | 15 s, no (S0-S3 use suite order) | 106 s, yes | 549 s, no (S0-S3 use suite order) | 35 s, yes |
| Mutants (body / import-time) | 1680 / 186 | 2866 / 198 | 1596 / 26 | 1200 / 80 |
| Sample (import-time) | 63: class-body 24, def-header 5, module-assign 29, module-other 5 | 63: class-body 12, def-header 1, module-assign 47, module-other 3 | 25: class-body 3, def-header 9, module-assign 13 | 62: class-body 3, def-header 18, module-assign 38, module-other 3 |
| G (ground truth) verdicts | killed 9, killed (collection) 7, survived 41, unviable 6 | killed 28, survived 17, unviable 18 | killed 7, survived 18 | killed 15, survived 47 |
| Reach run (once): wall vs null | 17 s (1.05x) | 72 s (1.93x) | 151 s (1.05x) | 36 s (0.88x) |
| Import-graph runs (once): files, summed wall | 24, 74 s | 13, 96 s | 27, 229 s | 2, 37 s |
| S0: mean tests selected | 956 (100%) | 5318 (100%) | 2690 (100%) | 765 (100%) |
| S1: mean tests selected | 769 (80%) | 2498 (47%) | 2690 (100%) | 765 (100%) |
| S2: mean tests selected | 194 (20%) | 1474 (28%) | 1747 (65%) | 49 (6%) |
| S3: mean tests selected | 194 (20%) | 1458 (27%) | 1747 (65%) | 49 (6%) |
| S0: vs G | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 0 missed / 0 labels differ |
| S1: vs G | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 0 missed / 0 labels differ |
| S2: vs G | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 1 missed / 6 labels differ | 0 missed / 0 labels differ |
| S3: vs G | 0 missed / 0 labels differ | 0 missed / 0 labels differ | 1 missed / 6 labels differ | 0 missed / 0 labels differ |
| S0: wall per mutant | 18.4 s | 52.0 s | 164.0 s | 40.0 s |
| S1: wall per mutant | 14.4 s (1.3x less than S0) | 32.7 s (1.6x less than S0) | 155.2 s (1.1x less than S0) | 40.5 s (1.0x less than S0) |
| S2: wall per mutant | 5.9 s (3.1x less than S0) | 28.1 s (1.9x less than S0) | 106.9 s (1.5x less than S0) | 20.5 s (2.0x less than S0) |
| S3: wall per mutant | 5.9 s (3.1x less than S0) | 27.1 s (1.9x less than S0) | 93.4 s (1.8x less than S0) | 20.9 s (1.9x less than S0) |
| S0: start-up + collection share | 6.5 s of 18.4 s | 8.2 s of 52.0 s | 12.4 s of 164.0 s | 3.8 s of 40.0 s |
| S1: start-up + collection share | 5.7 s of 14.4 s | 7.4 s of 32.7 s | 11.4 s of 155.2 s | 3.6 s of 40.5 s |
| S2: start-up + collection share | 4.3 s of 5.9 s | 7.4 s of 28.1 s | 8.7 s of 127.3 s | 3.3 s of 20.5 s |
| S3: start-up + collection share | 4.2 s of 5.9 s | 6.9 s of 27.1 s | 9.6 s of 111.2 s | 3.5 s of 20.9 s |
| S0: wall per survivor / per detected | 21.4 s / 12.7 s | 135.0 s / 21.3 s | 201.3 s / 68.0 s | 51.0 s / 5.6 s |
| S1: wall per survivor / per detected | 17.5 s / 8.5 s | 77.7 s / 16.1 s | 189.0 s / 68.4 s | 51.7 s / 5.4 s |
| S2: wall per survivor / per detected | 6.0 s / 5.7 s | 65.9 s / 14.1 s | 124.0 s / 63.2 s | 25.5 s / 4.6 s |
| S3: wall per survivor / per detected | 6.0 s / 5.8 s | 62.9 s / 13.9 s | 105.0 s / 63.7 s | 26.1 s / 4.7 s |
| VER-3, whole selection cached per order | S1 3 runs 35 s; S2 7 runs 45 s; S3 7 runs 45 s | S1 4 runs 180 s; S2 9 runs 730 s; S3 10 runs 748 s | S1 1 runs 127 s; S2 3 runs 271 s; S3 3 runs 271 s | S1 1 runs 39 s; S2 13 runs 90 s; S3 13 runs 90 s |
| VER-3, prefix to the killer | S0 9 runs 87 s; S1 9 runs 72 s; S2 9 runs 37 s; S3 9 runs 37 s | S0 21 runs 397 s; S1 21 runs 292 s; S2 21 runs 247 s; S3 21 runs 247 s | S0 7 runs 487 s; S1 7 runs 487 s; S2 7 runs 419 s; S3 7 runs 419 s | S0 12 runs 39 s; S1 12 runs 39 s; S2 13 runs 35 s; S3 13 runs 35 s |
| Sample wall, S0 vs S3 (+ reach run) | 1157 s vs 374 s (+17 s) | 3275 s vs 1708 s (+72 s) | 4100 s vs 2336 s (+151 s) | 2479 s vs 1299 s (+36 s) |
