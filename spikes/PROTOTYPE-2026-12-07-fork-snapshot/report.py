"""PROTOTYPE (throwaway): cross-project tables for the README from results/<project>/*.json."""
import json
import statistics as stx
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}


def load(p, f, default=None):
    import gzip
    fp = HERE / "results" / p / f
    if fp.exists():
        return json.load(open(fp, encoding="utf-8"))
    if fp.with_name(f + ".gz").exists():
        return json.load(gzip.open(fp.with_name(f + ".gz"), "rt", encoding="utf-8"))
    return default


def main(projects):
    A = {p: load(p, "analysis.json", {}) for p in projects}
    N = {p: load(p, "null.json") for p in projects}
    M = {p: load(p, "mutants.json") for p in projects}
    Z = {p: load(p, "zygotes.json") for p in projects}
    T = {p: load(p, "timing.json") for p in projects}
    R = {p: load(p, "reach.json") for p in projects}
    print("| | " + " | ".join(projects) + " |")
    print("|---|" + "---|" * len(projects))

    def row(label, fn):
        vals = []
        for p in projects:
            try:
                vals.append(fn(p))
            except Exception as e:  # noqa: BLE001
                vals.append(f"n/a ({type(e).__name__})")
        print(f"| {label} | " + " | ".join(str(v) for v in vals) + " |")

    def det(v):
        return v in DETECTED

    row("Tests; null run wall (fresh / forked)",
        lambda p: f"{len(N[p]['null1']['collected'])}; {N[p]['null1']['wall']:.0f} s / {N[p]['nullz']['wall']:.0f} s")
    row("Null run: fresh vs fresh / fresh vs forked outcome differences",
        lambda p: f"{len(N[p]['flaky_suite_order'])} / {len(N[p]['zygote_differs'])}")
    row("Mutants (body / import-time)", lambda p: f"{sum(1 for m in M[p] if m['region'] == 'runtime')} / "
                                                  f"{sum(1 for m in M[p] if m['region'] == 'import-time')}")
    row("Modules with import-time mutants / imported before collection (own zygote)",
        lambda p: f"{len(Z[p]['modules_with_import_time_mutants'])} / {len(Z[p]['need_own_zygote'])}")
    row("Shared zygote: fork point after (wall), RSS",
        lambda p: f"{Z[p]['zstats']['']['ready_wall']:.2f} s, {Z[p]['zstats']['']['rss_kb'] // 1024} MB")

    def zs(p, deep):
        return [v for k, v in Z[p]["zstats"].items() if k and k.startswith("deep:") == deep]

    def own(p):
        z = zs(p, False)
        if not z:
            return "none"
        w = [v["t"] for v in z]
        return f"{len(z)}: {min(w):.2f}-{max(w):.2f} s"
    row("Own shallow zygotes (sampled modules): fork point after (in-process)", own)
    row("Deep zygotes (sampled modules): fork point after (in-process), points",
        lambda p: f"{min(v['t'] for v in zs(p, True)):.2f}-{max(v['t'] for v in zs(p, True)):.2f} s, "
                  f"{dict(Counter(v['point'].split(':')[0] for v in zs(p, True)))}")
    row("At every fork point: threads / sockets / capture",
        lambda p: f"{sorted({len(v['threads']) for v in Z[p]['zstats'].values()})} / "
                  f"{sum(1 for v in Z[p]['zstats'].values() for t in v['fds'].values() if t.startswith('socket:'))} / "
                  f"{dict(Counter(v['capture'] for v in Z[p]['zstats'].values()))}")
    row("Sampled import-time mutants (S2 empty)",
        lambda p: f"{len(A[p])} ({sum(1 for r in A[p].values() if r['F'] == 'no coverage')})")
    row("F verdicts", lambda p: ", ".join(f"{k} {v}" for k, v in sorted(Counter(r['F'] for r in A[p].values()).items())))
    for v in ("Z", "Zd", "Zn"):
        row(f"{v} vs F: verdict / outcome vector / collected / probe hits equal",
            lambda p, v=v: (lambda have: f"{sum(1 for r in A[p].values() if r[v] == r['F'])}/{len(A[p])} / "
                                         f"{sum(r[v + '_outcomes_equal'] for r in have)}/{len(have)} / "
                                         f"{sum(r[v + '_collected_equal'] for r in have)}/{len(have)} / "
                                         f"{sum(r[v + '_probe_equal'] for r in have)}/{len(have)}")(
                [r for r in A[p].values() if v + "_outcomes_equal" in r]))
    row("F (Linux) vs Windows G: detection equal",
        lambda p: f"{sum(1 for r in A[p].values() if r['win_G'] and det(r['F']) == det(r['win_G']))}/"
                  f"{sum(1 for r in A[p].values() if r['win_G'])}")
    row("VER-3 prefix confirmations of killed: Fc / Zc / Zdc (summed wall, under load)",
        lambda p: (lambda cr: f"{len(cr)}: " + " / ".join(
            f"{dict(Counter(r[c] for r in cr))} {sum(r[c + '_wall'] for r in cr):.0f} s" for c in ("Fc", "Zc", "Zdc")))(
            [r for r in A[p].values() if "Fc" in r and r["F"] == "killed"]))
    row("Reach run (once) vs null", lambda p: f"{R[p]['wall'] / N[p]['null1']['wall']:.2f}x")

    print()
    print("Quiet machine (timing phase; stop at first failure; mean per mutant):")
    print()
    print("| | " + " | ".join(projects) + " |")
    print("|---|" + "---|" * len(projects))

    def tm(p, v, key="wall", f=stx.mean):
        t = T[p]
        return f([t["runs"][f"{m}|{v}"].get(key) or 0 for m in t["subset"]])
    row("Mutants timed (pool)", lambda p: f"{len(T[p]['subset'])} ({T[p]['pool']})")
    for v in ("F", "Z", "Zd"):
        row(f"{v} wall per mutant: mean / median", lambda p, v=v: f"{tm(p, v):.2f} / {tm(p, v, f=stx.median):.2f} s")
    for v in ("F", "Z", "Zd"):
        row(f"{v}: request to first test (wall - test loop), median",
            lambda p, v=v: f"{stx.median([r['wall'] - (r.get('run_elapsed') or 0) for k, r in T[p]['runs'].items() if k.endswith('|' + v)]):.2f} s")
    row("Test loop (F), median", lambda p: f"{stx.median([r.get('run_elapsed') or 0 for k, r in T[p]['runs'].items() if k.endswith('|F')]):.2f} s")
    row("Speed-up per mutant (mean): Z / Zd", lambda p: f"{tm(p, 'F') / tm(p, 'Z'):.2f}x / {tm(p, 'F') / tm(p, 'Zd'):.2f}x")
    row("Fork (os.fork in the zygote), median", lambda p: f"{stx.median([r['fork_ms'] for k, r in T[p]['runs'].items() if r.get('fork_ms') is not None]):.1f} ms")

    def proj(p):
        n = sum(1 for m in M[p] if m["region"] == "import-time")
        zt = T[p]["zstats"]
        shallow = sum(v["ready_wall"] for k, v in Z[p]["zstats"].items() if not k.startswith("deep:"))
        own = len(Z[p]["need_own_zygote"])
        sh = zt.get("", {}).get("ready_wall", 0.5)
        mods = len(Z[p]["modules_with_import_time_mutants"])
        f = n * tm(p, "F") / 60
        z = (n * tm(p, "Z") + (1 + own) * sh) / 60
        zd = (n * tm(p, "Zd") + mods * sh) / 60
        return f"{n} mutants: F {f:.1f} / Z {z:.1f} / Zd {zd:.1f} min"
    row("Projection, all import-time mutants (one at a time, incl. zygote start-ups)", proj)


if __name__ == "__main__":
    main(sys.argv[1:] or ["werkzeug", "dateutil", "pint", "mit"])
