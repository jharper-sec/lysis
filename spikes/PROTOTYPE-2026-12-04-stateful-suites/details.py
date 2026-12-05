"""PROTOTYPE: print every disagreement of one project with its explanation runs.
  python details.py <drf|fsa|star>"""
import json
import sys
from pathlib import Path

R = Path(__file__).resolve().parent / "results" / sys.argv[1]
an = json.loads((R / "analysis.json").read_text(encoding="utf-8"))
muts = {m["id"]: m for m in json.loads((R / "sample.json").read_text(encoding="utf-8"))["sample"]}
aud = {lt: json.loads((R / f"audited-{lt}.json").read_text(encoding="utf-8"))["results"] for lt in ("test", "run", "worker")}
orc = json.loads((R / "oracle.json").read_text(encoding="utf-8"))["results"]
cpr = json.loads((R / "cprime.json").read_text(encoding="utf-8"))["results"]
nai = json.loads((R / "naive.json").read_text(encoding="utf-8"))["results"]
for r in an["disagreements"]:
    m = muts[r["id"]]
    print(f"\n{r['id']} {m['region']} {m['module']}:{m['line']} {m['op']} {m['before']!r} -> {m['after']!r}")
    print(f"   a1={r['test']} a2={r['run']} a3={r['worker']} b={r['b']} c={r['c']} c'={r.get('cp', '-')}")
    for lt in ("test", "run", "worker"):
        a = aud[lt][r["id"]]
        if r.get(f"label_{lt}"):
            print(f"   a[{lt}] path={a['path']} esc={a.get('escalation')} route={a.get('route')} "
                  f"warm={(a.get('warm') or {}).get('verdict')}:{(a.get('warm') or {}).get('detail', '')[:120]}")
            print(f"        final: {a['final'].get('detail', '')[:160]}  -> LABEL {r[f'label_{lt}']}")
    if r.get("label_b"):
        print(f"   b: {nai[r['id']]}  -> LABEL {r['label_b']}")
    if r.get("label_cp"):
        print(f"   c': {cpr[r['id']].get('detail', '')[:160]}  -> LABEL {r['label_cp']}")
    print(f"   c: {orc[r['id']].get('detail', '')[:160]}")
    for k, v in r["explain"].items():
        print(f"     {k:9} {v.get('verdict')}: {str(v.get('detail', ''))[:150]}")
