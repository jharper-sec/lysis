"""PROTOTYPE (throwaway): cross-project tables for the README from results/<project>/*.json."""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}
STRATS = ("S0", "S1", "S2", "S3")


def load(p, f, default=None):
    import gzip
    fp = HERE / "results" / p / f
    if fp.exists():
        return json.load(open(fp, encoding="utf-8"))
    if fp.with_name(f + ".gz").exists():
        return json.load(gzip.open(fp.with_name(f + ".gz"), "rt", encoding="utf-8"))
    return default


def tfile(n):
    return n.split("::")[0]


def main(projects):
    print("| | " + " | ".join(projects) + " |")
    print("|---|" + "---|" * len(projects))
    rows = []

    def row(label, fn):
        vals = []
        for p in projects:
            try:
                vals.append(fn(p))
            except Exception as e:  # noqa: BLE001
                vals.append(f"n/a ({type(e).__name__})")
        print(f"| {label} | " + " | ".join(str(v) for v in vals) + " |")

    A = {p: load(p, "analysis.json", {}) for p in projects}
    N = {p: load(p, "null.json") for p in projects}
    M = {p: load(p, "mutants.json") for p in projects}
    CF = {p: load(p, "confirm.json", {}) for p in projects}
    CP = {p: load(p, "confirmp.json", {}) for p in projects}
    ST = {p: load(p, "strat.json", {}) for p in projects}
    R = {p: load(p, "reach.json") for p in projects}
    G = {p: load(p, "graph.json") for p in projects}

    row("Tests (suite order null run, wall / ready)",
        lambda p: f"{len(N[p]['null1']['collected'])} ({N[p]['null1']['wall']:.0f} s / {N[p]['null1']['ready']:.1f} s)")
    row("Fastest-first null run: wall, order-safe",
        lambda p: f"{N[p]['null_ff']['wall']:.0f} s, {'yes' if N[p]['fastest_first_safe'] else 'no (S0-S3 use suite order)'}")
    row("Mutants (body / import-time)", lambda p: f"{sum(1 for m in M[p] if m['region'] == 'runtime')} / "
                                                  f"{sum(1 for m in M[p] if m['region'] == 'import-time')}")
    row("Sample (import-time)", lambda p: f"{len(A[p])}: " + ", ".join(f"{k} {v}" for k, v in
                                                                        sorted(Counter(r['kind'] for r in A[p].values()).items())))
    row("G (ground truth) verdicts", lambda p: ", ".join(f"{k} {v}" for k, v in sorted(Counter(r['G'] for r in A[p].values()).items())))
    row("Reach run (once): wall vs null", lambda p: f"{R[p]['wall']:.0f} s ({R[p]['wall'] / N[p]['null1']['wall']:.2f}x)")
    row("Import-graph runs (once): files, summed wall", lambda p: f"{len(G[p])}, {sum(v['wall'] for v in G[p].values()):.0f} s")
    for s in STRATS:
        def sel(p, s=s):
            a = [r for r in A[p].values() if s in r]
            n = len(N[p]['null1']['collected'])
            m = sum(r[s + '_sel'] for r in a) / len(a)
            return f"{m:.0f} ({100 * m / n:.0f}%)"
        row(f"{s}: mean tests selected", sel)
    for s in STRATS:
        def miss(p, s=s):
            a = [r for r in A[p].values() if s in r]
            ms = sum(1 for r in a if r['G'] in DETECTED and r[s] not in DETECTED)
            lab = sum(1 for r in a if r[s] != r['G'])
            return f"{ms} missed / {lab} labels differ"
        row(f"{s}: vs G", miss)
    for s in STRATS:
        def cost(p, s=s):
            a = [r for r in A[p].values() if s in r]
            w = sum(r[s + '_wall'] for r in a) / len(a)
            w0 = sum(r['S0_wall'] for r in a) / len(a)
            return f"{w:.1f} s ({w0 / w:.1f}x less than S0)" if s != "S0" else f"{w:.1f} s"
        row(f"{s}: wall per mutant", cost)
    for s in STRATS:
        def split(p, s=s):
            a = [r for r in A[p].values() if s in r and r.get(s + '_ready') is not None]
            rd = sum(r[s + '_ready'] for r in a) / len(a)
            w = sum(r[s + '_wall'] for r in a) / len(a)
            return f"{rd:.1f} s of {w:.1f} s"
        row(f"{s}: start-up + collection share", split)
    for s in STRATS:
        def surv(p, s=s):
            a = [r for r in A[p].values() if s in r and r['G'] == 'survived']
            k = [r for r in A[p].values() if s in r and r['G'] in DETECTED]
            fs = lambda xs: sum(r[s + '_wall'] for r in xs) / len(xs) if xs else 0
            return f"{fs(a):.1f} s / {fs(k):.1f} s"
        row(f"{s}: wall per survivor / per detected", surv)

    def conf(p):
        out = []
        for s in ("S1", "S2", "S3"):
            hs = {ST[p][f"{mid}|{s}"].get("order_hash") for mid, r in A[p].items()
                  if r.get(s) in ("killed", "suspect")}
            c = sum(CF[p][h]['wall'] for h in hs if h in CF[p])
            out.append(f"{s} {len(hs)} runs {c:.0f} s")
        return "; ".join(out)
    row("VER-3, whole selection cached per order", conf)

    def confp(p):
        out = []
        for s in STRATS:
            keys = set()
            for mid, r in A[p].items():
                st = ST[p].get(f"{mid}|{s}")
                if st and r.get(s) in ("killed", "suspect"):
                    order = [x["nid"] for x in st["results"]]
                    import hashlib
                    keys.add(hashlib.sha1(json.dumps(order).encode()).hexdigest()[:12])
            c = sum(CP[p][k]['wall'] for k in keys if k in CP[p])
            out.append(f"{s} {len(keys)} runs {c:.0f} s")
        return "; ".join(out)
    row("VER-3, prefix to the killer", confp)

    def total(p, s):
        a = [r for r in A[p].values() if s in r]
        return sum(r[s + '_wall'] for r in a)
    row("Sample wall, S0 vs S3 (+ reach run)", lambda p: f"{total(p, 'S0'):.0f} s vs {total(p, 'S3'):.0f} s "
                                                        f"(+{R[p]['wall']:.0f} s)")


if __name__ == "__main__":
    main(sys.argv[1:] or ["werkzeug", "dateutil", "pint", "mit"])
