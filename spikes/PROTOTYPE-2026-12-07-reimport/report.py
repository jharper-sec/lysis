"""PROTOTYPE (throwaway): results/report.md from every project's results (rnull, analysis, long, timing)."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
ORDER = ["drf", "dot", "star", "werkzeug", "cloudpickle", "pebble"]


def load(p, f):
    fp = RES / p / f
    return json.load(open(fp, encoding="utf-8")) if fp.exists() else None


def main():
    out = ["# Re-import spike: generated report", ""]
    out += ["## Eligibility: consecutive whole-suite no-mutant sessions in one worker (`rnull`)", "",
            "Per variant: tests whose outcome differs from the fresh reference in sessions 1..k-1 (session 0 is a "
            "first session, like a fresh interpreter), collection equal, private MB after each session.", "",
            "| project | variant | outcome diffs per later session | collected equal | tool error | private MB |",
            "|---|---|---|---|---|---|"]
    for p in ORDER:
        r = load(p, "rnull.json")
        if not r:
            continue
        for v, rows in sorted(r.items()):
            later = rows[1:]
            out.append(f"| {p} | {v} | {', '.join(str(x['diff_n']) for x in later)} | "
                       f"{all(x['collected_same'] for x in later)} | "
                       f"{sum(1 for x in later if x['verdict'] == 'tool error')} | "
                       f"{' → '.join(str((x.get('mem') or [0, 0])[1]) for x in rows)} |")
    out += ["", "## Agreement with the fresh path (`agree` + `analyze`)", ""]
    for p in ORDER:
        a = load(p, "analysis.json")
        if not a:
            continue
        rep = a["report"]
        out += [f"### {p}", "", f"{rep['n']} sampled import-time mutants ({rep['runnable']} with a non-empty "
                f"selection); suite {rep['suite']} tests; Fc verdicts {rep['Fc']}; Fc mean wall {rep['Fc_wall_mean']} s "
                f"(under load).", "",
                "| variant | raw verdicts | escalated (why) | raw detection ≠ Fc | final detection ≠ Fc | "
                "same verdict, outcomes / collected / probe ≠ | unconfirmed in-worker kills | fresh VER-3 would confirm a false kill | "
                "canaries (failed) | mean wall s | MB at end | threads at end |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for v, x in rep.items():
            if not isinstance(x, dict) or not x.get("raw"):
                continue
            out.append(f"| {v} | {x['raw']} | {x['escalated']} | {len(x['raw_detection_diff'])} | "
                       f"{len(x['final_detection_diff'])} | {len(x['same_verdict_outcome_diff'])} / "
                       f"{len(x['same_verdict_collected_diff'])} / {len(x['probe_diff'])} | "
                       f"{x['kills_in_worker_unconfirmed']} | {len(x['fresh_confirmation_would_confirm_false_kill'])} | "
                       f"{x['canaries']} ({x['canaries_failed']}) | {x['wall_mean']} | "
                       f"{[m[1] for m in x['mem_last'] if m]} | {x['threads_last']} |")
        if rep.get("timing"):
            out += ["", "Quiet machine (stop at first failure): " + "; ".join(
                f"{v}: wall mean {t['wall_mean']} s, median {t['wall_median']} s, first test {t['ready_median']} s, "
                f"CPU {t['cpu_mean']} s" for v, t in rep["timing"].items())]
        out.append("")
    out += ["## Hundreds of sessions in one worker (`long`)", ""]
    for p in ORDER:
        for f in sorted((RES / p).glob("long-*.json")) if (RES / p).exists() else []:
            d = json.load(open(f, encoding="utf-8"))
            rows = d["rows"]
            if not rows:
                continue
            mem = [r["mem"][1] for r in rows if r.get("mem")]
            out.append(f"- **{p} {f.stem[5:]}**: {len(rows)} sessions, {sum(1 for r in rows if r['diff_n'])} with an "
                       f"outcome differing from Fc, restarts {rows[-1]['restarts']}; private MB {mem[0]} → {mem[-1]} (peak {max(mem)}); "
                       f"threads {rows[0].get('threads')} → {rows[-1].get('threads')}; purge "
                       f"{rows[0].get('purge_s')} → {rows[-1].get('purge_s')} s (max {max(r.get('purge_s') or 0 for r in rows)}); "
                       f"statuses {sorted({r['status'] for r in rows})}; canaries "
                       f"{sum(1 for c in d['canaries'] if c['ok'])}/{len(d['canaries'])} clean.")
    (RES / "report.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("wrote", RES / "report.md")


if __name__ == "__main__":
    main()
