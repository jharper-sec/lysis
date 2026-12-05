"""PROTOTYPE: aggregate results/<project>/*.json into the README's markdown tables."""
import json
import statistics as st
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = ["mit", "dateutil", "werkzeug"]
NAMES = {"mit": "more-itertools 11.2.1", "dateutil": "python-dateutil 4.0.0", "werkzeug": "werkzeug 3.1.9"}


def load(p, fn):
    f = HERE / "results" / p / fn
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def pct(a, b):
    return f"{a}/{b} ({100 * a / b:.1f}%)" if b else "-"


def ms(xs):
    return f"{1000 * st.mean(xs):.0f} ms" if xs else "-"


def s(xs):
    return f"{st.mean(xs):.2f} s" if xs else "-"


def flips(p, k):
    """Score-flipping disagreements on body mutants: one side killed, the other survived."""
    an = load(p, "analysis.json")
    rs = [r for r in an["rows"] if r["region"] == "runtime"]
    return sum(1 for r in rs if {r[k], r["c"]} == {"killed", "survived"})


def main():
    rows = {}
    for p in PROJ:
        smp, aud, summ = load(p, "sample.json"), load(p, "audited.json"), load(p, "summary.json")
        base, tim, seq, nai = load(p, "baseline.json"), load(p, "timing.json"), load(p, "fresh_seq.json"), \
            load(p, "naive.json")
        if not (smp and aud and summ):
            continue
        info = smp["info"]
        res = aud["results"]
        rt = {k: v for k, v in res.items() if v["region"] == "runtime"}
        it = {k: v for k, v in res.items() if v["region"] == "import-time"}
        warm = [v["cost"] for v in rt.values() if v["path"] == "warm"]
        esc = [v["cost"] for v in rt.values() if v["path"] == "warm->fresh"]
        fresh_it = [v["cost"] for v in it.values()]
        r = {
            "tests": len(base["ready"]["tests"]),
            "population": f"{info['population']} ({info['runtime']} body / {info['import_time']} import-time)",
            "covered": f"{info['runtime_covered']} body / {info['import_time_reached']} import-time",
            "sample": f"{info['sampled_runtime']} body + {info['sampled_import_time']} import-time",
            "esc": f"{summ['escalated']}/{len(rt)} ({100 * summ['escalated'] / len(rt):.1f}%)",
            "esc_by": ", ".join(f"{k} {n}" for k, n in sorted(summ["escalations"].items())) or "-",
            "recycles": aud["stats"].get("warm_recycled", 0),
            "a_c": pct(*summ["a_vs_c_runtime"]),
            "a4_c": pct(*summ["a_ver4_vs_c_runtime"]),
            "b_c": pct(*summ["b_vs_c_runtime"]),
            "a_c_it": pct(*summ["a_vs_c_import"]),
            "b_c_it": pct(*summ["b_vs_c_import"]),
            "warm": ms(warm), "escalated": s(esc), "fresh_it": s(fresh_it),
            "fresh_seq": s([x["cost"] for x in seq]) if seq else "-",
            "ver4": f"{len(summ['ver4_converted'])}/{summ['ver4_checked']}",
            "ver4_real": f"{len(summ['ver4_converted']) - len(summ.get('ver4_converted_order_artefact', []))}",
            "flips": flips(p, "a"), "flips4": flips(p, "a_ver4"), "flips_b": flips(p, "b"),
            "missed_leaks": sum(n for k, n in summ["labels_a"].items() if "leak" in k),
            "naive_leaks": sum(n for k, n in summ["labels_b"].items() if "leak" in k),
            "warm_median": f"{1000 * st.median(warm):.0f} ms" if warm else "-",
            "verdicts_a": summ["verdicts_a"], "verdicts_c": summ["verdicts_c"],
            "audited_wall": f"{aud['elapsed'] / 60:.1f} min",
            "naive_wall": f"{nai['elapsed'] / 60:.1f} min" if nai else "-",
        }
        if tim:
            def best(k, f="suite"):
                return min(x[f] for x in tim[k])
            plain = best("plain_harness")
            r["t_cli"] = f"{min(x['total'] for x in tim['pytest_cli']):.1f} s"
            r["t_plain"] = f"{plain:.1f} s"
            r["t_inst"] = f"{best('instrumented_inactive'):.1f} s ({best('instrumented_inactive') / plain:.2f}x)"
            r["t_cov"] = f"{best('coverage'):.1f} s ({best('coverage') / plain:.2f}x)"
            r["t_start"] = (f"{best('plain_harness', 'startup'):.1f} / {best('instrumented_inactive', 'startup'):.1f}"
                            f" s")
        rows[p] = r
    keys = [("tests", "Tests collected (after deselection)"), ("population", "Mutant population"),
            ("covered", "Covered / reached"), ("sample", "Sample (seed 20261204)"),
            ("esc", "Escalations (body mutants)"), ("esc_by", "  by reason"), ("recycles", "Warm-worker recycles"),
            ("a_c", "**(a) audited vs (c) oracle**, body"), ("a4_c", "(a') audited + VER-4 vs (c), body"),
            ("b_c", "(b) naive vs (c), body"), ("a_c_it", "(a) vs (c), import-time"),
            ("b_c_it", "(b) vs (c), import-time"), ("ver4", "VER-4: survivors turned into kills (raw)"),
            ("ver4_real", "VER-4: ... excluding order artefacts"),
            ("flips", "**Score flips (killed<->survived), (a) vs (c), body**"), ("flips4", "Score flips, (a') vs (c), body"),
            ("flips_b", "Score flips, (b) vs (c), body"),
            ("missed_leaks", "**State leaks the audit missed**"), ("naive_leaks", "State leaks in naive mode"),
            ("warm", "Cost/mutant, warm (mean)"), ("warm_median", "Cost/mutant, warm (median)"), ("escalated", "Cost/mutant, escalated"),
            ("fresh_seq", "Cost/mutant, fresh-only (body)"), ("fresh_it", "Cost/mutant, fresh (import-time)"),
            ("audited_wall", "Audited pipeline wall time (sample)"), ("naive_wall", "Naive warm wall time"),
            ("t_cli", "Suite, plain `pytest`"), ("t_plain", "Suite, harness, no instrumentation"),
            ("t_inst", "Suite, instrumented, no mutant"), ("t_cov", "Suite, coverage mode"),
            ("t_start", "Worker startup plain / instrumented")]
    ps = [p for p in PROJ if p in rows]
    print("| Metric | " + " | ".join(NAMES[p] for p in ps) + " |")
    print("|---|" + "---|" * len(ps))
    for k, label in keys:
        print(f"| {label} | " + " | ".join(str(rows[p].get(k, "-")) for p in ps) + " |")
    print()
    for p in ps:
        print(p, "verdicts a:", rows[p]["verdicts_a"], " c:", rows[p]["verdicts_c"])
        summ = load(p, "summary.json")
        print("   a!=c labels:", summ["labels_a"])
        print("   b!=c labels:", summ["labels_b"])


if __name__ == "__main__":
    sys.exit(main())
