"""PROTOTYPE: dump every disagreement with the evidence used to explain it."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(p, only_runtime=False):
    d = HERE / "results" / p
    L = lambda f: json.loads((d / f).read_text(encoding="utf-8"))  # noqa: E731
    smp = {m["id"]: m for m in L("sample.json")["sample"]}
    aud, nai, orc = L("audited.json")["results"], L("naive.json")["results"], L("oracle.json")["results"]
    for r in L("analysis.json")["disagreements"]:
        if only_runtime and r["region"] != "runtime":
            continue
        if not (r.get("label_a") or r.get("label_b")):
            continue  # VER-4-only rows are summarised separately
        m, e = smp[r["id"]], r["explain"]
        print(f"### {p} {r['id']} {m['module']}:{m['line']} ({m['region']}, {m['op']}) "
              f"`{m['before'][:60]}` -> `{m['after'][:60]}`")
        print(f"  a={r['a']} [{aud[r['id']]['path']} {aud[r['id']].get('escalation') or ''}] "
              f"{aud[r['id']]['final'].get('detail', '')[:150]}")
        if "warm" in aud[r["id"]]:
            print(f"     warm raw: {aud[r['id']]['warm'].get('verdict')} {aud[r['id']]['warm'].get('detail', '')[:150]}")
        print(f"  b={r['b']} {str(nai[r['id']].get('killer') or nai[r['id']].get('detail') or '')[:120]} "
              f"{(nai[r['id']].get('msg') or '')[:100]}")
        print(f"  c={r['c']} {orc[r['id']].get('detail', '')[:150]}  failures={orc[r['id']].get('failures')}")
        for k in ("c2", "null", "d", "e"):
            if k in e:
                print(f"    {k}: {e[k].get('verdict')} {str(e[k].get('detail', ''))[:140]}")
        print(f"  label a: {r.get('label_a')} | label b: {r.get('label_b')}\n")


if __name__ == "__main__":
    main(sys.argv[1], "--runtime" in sys.argv)
