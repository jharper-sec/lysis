| | werkzeug | dateutil | pint | mit |
|---|---|---|---|---|
| Tests; null run wall (fresh / forked) | 956; 5 s / 4 s | 5318; 16 s / 15 s | 2690; 41 s / 36 s | 765; 99 s / 99 s |
| Null run: fresh vs fresh / fresh vs forked outcome differences | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Mutants (body / import-time) | 1680 / 186 | 2866 / 201 | 1596 / 26 | 1200 / 80 |
| Modules with import-time mutants / imported before collection (own zygote) | 26 / 0 | 8 / 4 | 9 / 8 | 2 / 0 |
| Shared zygote: fork point after (wall), RSS | 0.53 s, 38 MB | 0.51 s, 37 MB | 0.64 s, 43 MB | 0.55 s, 35 MB |
| Own shallow zygotes (sampled modules): fork point after (in-process) | none | 3: 0.39-0.44 s | 8: 0.42-0.57 s | none |
| Deep zygotes (sampled modules): fork point after (in-process), points | 0.50-0.98 s, {'import': 20} | 0.39-0.49 s, {'import': 6} | 0.42-0.55 s, {'import': 8} | 0.78-0.82 s, {'import': 2} |
| At every fork point: threads / sockets / capture | [1] / 0 / {'suspended': 1, 'started': 20} | [1] / 0 / {'suspended': 1, 'started': 9} | [1] / 0 / {'suspended': 1, 'started': 16} | [1] / 0 / {'suspended': 1, 'started': 2} |
| Sampled import-time mutants (S2 empty) | 63 (0) | 63 (0) | 25 (4) | 62 (0) |
| F verdicts | killed 9, killed (collection) 7, survived 41, unviable 6 | killed 28, not activated 3, survived 14, unviable 18 | killed 8, no coverage 4, survived 13 | killed 15, survived 47 |
| Z vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| Zd vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 59/63 | 63/63 / 63/63 / 63/63 / 47/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| Zn vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| F (Linux) vs Windows G: detection equal | 63/63 | 63/63 | 24/25 | 62/62 |
| VER-3 prefix confirmations of killed: Fc / Zc / Zdc (summed wall, under load) | 9: {'confirmed': 9} 17 s / {'confirmed': 9} 10 s / {'confirmed': 9} 8 s | 28: {'confirmed': 28} 65 s / {'confirmed': 28} 50 s / {'confirmed': 28} 40 s | 8: {'confirmed': 6, 'suspect': 2} 138 s / {'confirmed': 6, 'suspect': 2} 133 s / {'confirmed': 6, 'suspect': 2} 144 s | 15: {'confirmed': 15} 121 s / {'confirmed': 15} 157 s / {'confirmed': 15} 69 s |
| Reach run (once) vs null | 1.13x | 1.02x | 1.12x | 0.92x |

Quiet machine (timing phase; stop at first failure; mean per mutant):

| | werkzeug | dateutil | pint | mit |
|---|---|---|---|---|
| Mutants timed (pool) | 12 (2) | 12 (2) | 12 (2) | 12 (2) |
| F wall per mutant: mean / median | 1.62 / 1.42 s | 1.65 / 1.57 s | 28.84 / 34.61 s | 18.86 / 7.18 s |
| Z wall per mutant: mean / median | 1.22 / 0.96 s | 1.27 / 1.22 s | 28.50 / 34.25 s | 19.11 / 6.61 s |
| Zd wall per mutant: mean / median | 1.20 / 1.00 s | 1.28 / 1.22 s | 28.44 / 34.16 s | 25.97 / 6.63 s |
| F: request to first test (wall - test loop), median | 1.11 s | 1.29 s | 1.83 s | 0.77 s |
| Z: request to first test (wall - test loop), median | 0.69 s | 0.91 s | 1.42 s | 0.24 s |
| Zd: request to first test (wall - test loop), median | 0.67 s | 0.95 s | 1.39 s | 0.20 s |
| Test loop (F), median | 0.16 s | 0.11 s | 32.76 s | 6.44 s |
| Speed-up per mutant (mean): Z / Zd | 1.33x / 1.36x | 1.30x / 1.29x | 1.01x / 1.01x | 0.99x / 0.73x |
| Fork (os.fork in the zygote), median | 0.9 ms | 0.7 ms | 0.7 ms | 1.0 ms |
| Projection, all import-time mutants (one at a time, incl. zygote start-ups) | 186 mutants: F 5.0 / Z 3.8 / Zd 3.9 min | 201 mutants: F 5.5 / Z 4.3 / Zd 4.3 min | 26 mutants: F 12.5 / Z 12.4 / Zd 12.4 min | 80 mutants: F 25.1 / Z 25.5 / Zd 34.6 min |
