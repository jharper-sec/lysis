"""PROTOTYPE: tables for the README from results/<project>/ (one run's verdicts + comparison)."""
import json, statistics, sys
from collections import Counter
from pathlib import Path

res = Path("results") / sys.argv[1]
tag = sys.argv[2] if len(sys.argv) > 2 else ""
V = json.load(open(res / f"verdicts{tag}.json"))
C = json.load(open(res / f"comparison{tag}.json"))
T = json.load(open(res / f"trust-report{tag}.json"))
O = json.load(open(res / "oracle.json"))
med = lambda xs: round(statistics.median(xs), 3) if xs else None
p95 = lambda xs: round(sorted(xs)[int(.95 * len(xs))], 3) if xs else None

warm = [s["wall"] for r in V for s in r["trail"] if s["step"] == "warm" and s.get("status") == "ok"]
fresh_imp = [s["wall"] for r in V for s in r["trail"] if s["step"] == "fresh" and r["mutant"]["kind"] != "body"
             and not s["why"].startswith(("escalated", "VER-8"))]
fresh_body = [s["wall"] for r in V for s in r["trail"] if s["step"] == "fresh" and r["mutant"]["kind"] == "body"
              and not s["why"].startswith(("escalated", "VER-8"))]
esc = [s["wall"] for r in V for s in r["trail"] if s["step"] == "fresh" and s["why"].startswith("escalated")]
orc = [r["wall"] for r in O["results"].values()]
sel = [len(r["plan"]["tests"]) for r in V if r["mutant"]["kind"] != "body"]
warm_tests = [s["ran"] for r in V for s in r["trail"] if s["step"] == "warm" and s.get("status") == "ok"]
print(f"## {sys.argv[1]} {tag or '(latest)'}\n")
print(f"agreement with oracle: {C['agree']}/{C['n']} ({100*C['agree']/C['n']:.1f} %); table {C['table']}\n")
print("| per-mutant wall (s) | n | median | p95 |\n|---|---|---|---|")
for name, xs in [("warm (in worker)", warm), ("fresh, import-time (PERF-7 selection)", fresh_imp),
                 ("fresh, body point reached at collection/session", fresh_body), ("fresh, escalation", esc),
                 ("oracle (whole suite, plain source)", orc)]:
    print(f"| {name} | {len(xs)} | {med(xs)} | {p95(xs)} |")
print(f"\ntests run per warm mutant: median {med(warm_tests)}; import-time selection: median {med(sel)} of "
      f"{T['baseline']['passing']} ({T['perf7']})")
print(f"\nlysis total {T['timing']} vs oracle {round(O['wall'])} s (8 workers)")
print("\nverdicts:", T["verdicts"])
print("\nexact pairs (lysis, oracle):")
for e in C["exact"]:
    print(f"  {e[0]} : {e[1]}")
