"""PROTOTYPE (throwaway): results/report.md from the per-project result files."""
import gzip
import json
import statistics as st
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = ["werkzeug", "dateutil", "pint", "mit"]
NAMES = {"werkzeug": "werkzeug", "dateutil": "dateutil", "pint": "pint", "mit": "more-itertools"}


def load(p, f):
    d = HERE / "results" / p
    if (d / f).exists():
        return json.load(open(d / f, encoding="utf-8"))
    if (d / (f + ".gz")).exists():
        return json.load(gzip.open(d / (f + ".gz"), "rt", encoding="utf-8"))
    return None


def row(label, fn):
    cells = []
    for p in PROJ:
        try:
            cells.append(str(fn(p)))
        except Exception:  # noqa: BLE001
            cells.append("—")
    return f"| {label} | " + " | ".join(cells) + " |"


def fmt_counts(c):
    return ", ".join(f"{k} {v}" for k, v in sorted(c.items(), key=lambda kv: -kv[1]))


def main():
    A = {p: load(p, "analysis.json") for p in PROJ}
    W = {p: load(p, "warm.json") for p in PROJ}
    N = {p: load(p, "floor-null.json") for p in PROJ}
    C = {p: load(p, "canary.json") for p in PROJ}
    I = {p: load(p, "importtime.json") for p in PROJ}
    G = {p: load(p, "agree.json") for p in PROJ}
    out = ["# Windows-floor spike: results", "", "| | " + " | ".join(NAMES[p] for p in PROJ) + " |",
           "|---|" + "---|" * len(PROJ)]
    R = lambda p: A[p]["report"]  # noqa: E731
    out.append(row("Sampled import-time mutants", lambda p: R(p)["n"]))
    out.append(row("G verdicts (import-time spike, whole suite)", lambda p: fmt_counts(R(p)["G"])))
    for v in ("F", "Fc", "R"):
        out.append(row(f"{v} verdicts (S2, suite order, no stop)", lambda p, v=v: fmt_counts(R(p)[v])))
    for a in ("Fc", "R"):
        out.append(row(f"{a} vs F: verdict / outcome vector / collected / probe hits equal",
                       lambda p, a=a: "{0}/{1} / {2}/{1} / {3}/{1} / {4}/{1}".format(
                           R(p)[f"{a}_vs_F"]["compared"] - len(R(p)[f"{a}_vs_F"]["verdict_diff"]),
                           R(p)[f"{a}_vs_F"]["compared"],
                           R(p)[f"{a}_vs_F"]["compared"] - len(R(p)[f"{a}_vs_F"]["outcome_diff"]),
                           R(p)[f"{a}_vs_F"]["compared"] - len(R(p)[f"{a}_vs_F"]["collected_diff"]),
                           R(p)[f"{a}_vs_F"]["compared"] - len(R(p)[f"{a}_vs_F"]["probe_diff"]))))
    out.append(row("F vs G: detection differs", lambda p: len(R(p)["F_vs_G_detection_diff"])))
    out.append(row("Timeouts re-run (VER-8): F / Fc / R",
                   lambda p: " / ".join(str(sum(1 for k, r in G[p].items() if k.endswith("|" + v) and "first" in r))
                                        for v in ("F", "Fc", "R"))))
    out.append(row("R canaries (whole suite, no mutant, after the worker's share): outcome diffs",
                   lambda p: ", ".join(f"{len(c['diff_vs_ref'])} after {c['served']}" for c in C[p].values())))
    out.append(row("R worker restarts (timeouts / crashes)", lambda p: sum(c["restarts"] for c in C[p].values())))
    out.append(row("Whole-suite collection, no test: F / Fc cold / Fc warm (s)",
                   lambda p: f"{W[p]['F']['ready_wall']:.2f} / {W[p]['cold']['ready_wall']:.2f} / "
                             f"{W[p]['warm1']['ready_wall']:.2f}"))
    out.append(row("Cache: .pyc files, MB; .pyc in the project tree",
                   lambda p: f"{W[p]['pyc_files']}, {W[p]['pyc_mb']}; {W[p]['pyc_in_project']}"))
    out.append(row("Null run, whole suite: F / Fc / R1 / R2 wall (s)",
                   lambda p: " / ".join(f"{N[p][k]['wall']:.1f}" for k in ("F", "Fc", "R1", "R2"))))
    out.append(row("Null run, whole suite: F / Fc / R1 / R2 ready (s)",
                   lambda p: " / ".join(f"{N[p][k]['ready_wall']:.2f}" for k in ("F", "Fc", "R1", "R2"))))
    out.append(row("Null run outcome diffs vs import-time null: F / Fc / R1 / R2",
                   lambda p: " / ".join(str(len(N[p][k]["diff_vs_ref"])) for k in ("F", "Fc", "R1", "R2"))))
    out.append(row("R per session: kept-module attributes rebound (restored)",
                   lambda p: ", ".join(sorted(N[p]["R2"]["rebound"]))))
    out.append(row("R per session: snapshot + purge/restore (ms)",
                   lambda p: f"{1000 * N[p]['R2']['snap_s']:.0f} + {1000 * N[p]['R2']['purge_s']:.0f}"))
    out += ["", "Quiet machine (`timing`: stop at first failure, pool 2, F / Fc / R interleaved):", "",
            "| | " + " | ".join(NAMES[p] for p in PROJ) + " |", "|---|" + "---|" * len(PROJ)]
    T = lambda p, v: R(p)["timing"][v]  # noqa: E731
    out.append(row("Mutants timed", lambda p: T(p, "F")["n"]))
    for k, lab in (("ready_median", "request to first test, median (s)"), ("wall_mean", "wall per mutant, mean (s)"),
                   ("wall_median", "wall per mutant, median (s)"), ("cpu_mean", "worker CPU per mutant, mean (s)"),
                   ("loop_median", "test loop, median (s)")):
        out.append(row(f"F / Fc / R: {lab}", lambda p, k=k: " / ".join(f"{T(p, v)[k]:.2f}" for v in ("F", "Fc", "R"))))
    out.append(row("Speed-up per mutant (mean wall): Fc / R vs F",
                   lambda p: f"{T(p, 'F')['wall_mean'] / T(p, 'Fc')['wall_mean']:.2f}× / "
                             f"{T(p, 'F')['wall_mean'] / T(p, 'R')['wall_mean']:.2f}×"))
    out.append(row("F marks, median (s): interpreter / sessionstart / collection / ready",
                   lambda p: f"{T(p, 'F')['startup_median']:.2f} / {T(p, 'F')['sessionstart_median']:.2f} / "
                             f"{T(p, 'F')['collection_median']:.2f} / {T(p, 'F')['ready_median']:.2f}"))
    out.append(row("Fc marks, median (s)",
                   lambda p: f"{T(p, 'Fc')['startup_median']:.2f} / {T(p, 'Fc')['sessionstart_median']:.2f} / "
                             f"{T(p, 'Fc')['collection_median']:.2f} / {T(p, 'Fc')['ready_median']:.2f}"))
    out.append(row("R marks, median (s), from request",
                   lambda p: f"— / {T(p, 'R')['sessionstart_median']:.2f} / "
                             f"{T(p, 'R')['collection_median']:.2f} / {T(p, 'R')['ready_median']:.2f}"))
    out.append(row("Timing verdicts equal across F / Fc / R",
                   lambda p: f"{R(p)['timing_verdicts_equal']}/{R(p)['timing_verdicts_n']}"))
    out += ["", "Import time, whole-suite collection, self time by origin (ms; `-X importtime`):", ""]
    for p in PROJ:
        if I[p]:
            out.append(f"- {NAMES[p]}: F {I[p]['F']['groups_ms']} · Fc {I[p]['Fc']['groups_ms']}")
    # disagreements in detail
    out += ["", "Disagreements with F (agree phase):", ""]
    for p in PROJ:
        rows = A[p]["rows"]
        for a in ("Fc", "R"):
            for k in R(p)[f"{a}_vs_F"]["verdict_diff"] + [x for x in R(p)[f"{a}_vs_F"]["outcome_diff"]
                                                         if x not in R(p)[f"{a}_vs_F"]["verdict_diff"]]:
                r = rows[k]
                out.append(f"- {NAMES[p]} {k}: G={r['G']} F={r.get('F')} {a}={r.get(a)} "
                           f"(R session #{r.get('R_serve_n')})")
    if out[-1] == "":
        out.append("None: every Fc and R run matched F in verdict, per-test outcomes, collected tests and probe hits "
                   "(R with purge v2; v1's werkzeug runs are in `agree-R-purge-v1.json`).")
    (HERE / "results" / "report.md").write_text("\n".join(out) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
