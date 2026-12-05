"""PROTOTYPE: aggregate results/<project>/*.json into the README tables (markdown on stdout)."""
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

R = Path(__file__).resolve().parent / "results"
PROJ = [p for p in ["drf", "fsa", "star"] if (R / p / "summary.json").exists()]
LT = ["test", "run", "worker"]
LTN = {"test": "a1 per test", "run": "a2 per mutant run", "worker": "a3 across mutants"}


def load(p, f):
    fp = R / p / f
    return json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else None


def best(xs, k):
    return min(x[k] for x in xs) if xs else float("nan")


DET = {"killed", "killed-collection", "timeout", "unviable", "crashed"}


def adjusted(p, k, region):
    """(disagreements, n, flips) vs (c) after every timed-out run was re-run one at a time (quiet.json)."""
    an = load(p, "analysis.json")
    q = (load(p, "quiet.json") or {}).get("rows", {})
    d = n = f = 0
    for r in an["rows"]:
        if r["region"] != region or r[k] is None:
            continue
        qq = q.get(r["id"], {})
        c = cat(qq["c"]["verdict"]) if "c" in qq else r["c"]
        x = cat(qq[f"a_{k}"]["verdict"]) if f"a_{k}" in qq else r[k]
        n += 1
        d += x != c
        f += (x in DET and c in ("survived", "not activated")) or (c in DET and x in ("survived", "not activated"))
    return d, n, f


def cat(v):
    if v is None:
        return None
    if v.startswith("killed (collection)"):
        return "killed-collection"
    if v.startswith("killed"):
        return "killed"
    return v  # same as run_stateful.cat


def row(name, vals):
    print(f"| {name} | " + " | ".join(str(v) for v in vals) + " |")


def main():
    D = {p: {f: load(p, f + ".json") for f in ["sample", "baseline", "summary", "naive", "oracle", "cprime", "ver4",
                                                "timing", "fresh_seq", "analysis"] + [f"audited-{lt}" for lt in LT]}
         for p in PROJ}
    print("| Metric | " + " | ".join(PROJ) + " |")
    print("|---|" + "---|" * len(PROJ))
    row("Tests collected", [len(D[p]["baseline"]["ready"]["tests"]) for p in PROJ])
    row("Mutant population (body / import-time)",
        [f"{D[p]['sample']['info']['population']} ({D[p]['sample']['info']['runtime']} / "
         f"{D[p]['sample']['info']['import_time']})" for p in PROJ])
    row("Covered body / reached import-time",
        [f"{D[p]['sample']['info']['runtime_covered']} / {D[p]['sample']['info']['import_time_reached']}" for p in PROJ])
    row("Body points reached during collection",
        [D[p]["sample"]["info"]["runtime_reached_during_collection"] for p in PROJ])
    row("Sample (seed)", [f"{D[p]['sample']['info']['sampled_runtime']} body + {D[p]['sample']['info']['sampled_import_time']}"
                          f" import-time ({D[p]['sample']['info']['seed']})" for p in PROJ])
    for lt in LT:
        row(f"Non-re-runnable tests, {LTN[lt]}", [len(D[p]["baseline"]["passes"][lt]["nonrerun"]) for p in PROJ])
    for lt in ["test", "run"]:
        row(f"Order-safety, fastest-first, {LTN[lt]}",
            [("safe" if D[p]["baseline"]["order"][lt]["safe"] else f"UNSAFE ({len(D[p]['baseline']['order'][lt]['unsafe'])} tests)")
             for p in PROJ])
    for lt in LT:
        row(f"No-mutant suite failures, {LTN[lt]} (pass1 / pass2)",
            [f"{len(D[p]['baseline']['passes'][lt]['fail1'])} / {len(D[p]['baseline']['passes'][lt]['fail2'])}" for p in PROJ])
    print()
    for lt in LT:
        print(f"**{LTN[lt]}**\n")
        print("| Metric | " + " | ".join(PROJ) + " |")
        print("|---|" + "---|" * len(PROJ))
        vals = {k: [] for k in ["route", "esc", "rec", "avc", "avci", "flip", "leak", "warm", "warmmed", "escc", "fr", "wall",
                                 "null", "hi", "tde"]}
        for p in PROJ:
            a = D[p][f"audited-{lt}"]
            res, st = a["results"], a["stats"]
            s = D[p]["summary"]
            rt = [r for r in res.values() if r["region"] == "runtime"]
            routes = Counter(r.get("route") for r in res.values() if r["path"] == "fresh-routed")
            vals["route"].append(", ".join(f"{k} {v}" for k, v in sorted(routes.items())) or "0")
            esc = Counter(r["escalation"] for r in rt if r.get("escalation"))
            vals["esc"].append(f"{sum(esc.values())}" + (f" ({', '.join(f'{k} {v}' for k, v in sorted(esc.items()))})" if esc else ""))
            vals["rec"].append(st.get("warm_recycled", 0))
            n, d = s[f"{lt}_vs_c_runtime"]
            vals["avc"].append(f"{n}/{d} ({100 * n / max(d, 1):.1f}%)")
            n, d = s[f"{lt}_vs_c_import"]
            vals["avci"].append(f"{n}/{d}")
            vals["flip"].append(f"{s[f'{lt}_flips_runtime']} / {s[f'{lt}_flips_import']}")
            vals["leak"].append(sum(v for k, v in s[f"labels_{lt}"].items() if "LEAK" in k))
            w = [r["cost"] for r in rt if r["path"] == "warm"]
            vals["warm"].append(f"{1000 * statistics.mean(w):.0f} ms" if w else "-")
            vals["warmmed"].append(f"{1000 * statistics.median(w):.0f} ms" if w else "-")
            e = [r["cost"] for r in rt if r["path"] == "warm->fresh"]
            vals["escc"].append(f"{statistics.mean(e):.1f} s" if e else "-")
            fr = [r["cost"] for r in res.values() if r["path"] == "fresh-routed"]
            vals["fr"].append(f"{statistics.mean(fr):.1f} s ({len(fr)})" if fr else "-")
            vals["wall"].append(f"{a['elapsed'] / 60:.1f} min")
            vals["null"].append(f"{st.get('null_runs', 0)} runs, {st.get('null_cost', 0):.0f} s, {st.get('null_hits', 0)} hits; "
                                f"rejected {st.get('fresh_kill_rejected_by_null', 0)}")
            vals["hi"].append(st.get("runs_with_hi_scope_setup_under_mutant", 0))
            vals["tde"].append(st.get("boundary_teardown_errors", 0))
        row("Routed fresh (v0.5: import-time, collection-time, non-re-runnable)", vals["route"])
        row("Escalations, body (by reason)", vals["esc"])
        row("Warm-worker recycles", vals["rec"])
        row("**(a) vs (c), body**", vals["avc"])
        row("(a) vs (c), import-time", vals["avci"])
        row("**Score flips, body / import-time**", vals["flip"])
        row("**State leaks the audit missed**", vals["leak"])
        row("**(a) vs (c), body / import-time, every timeout re-run one at a time**",
            [("{}/{} / {}/{}, flips {}".format(*adjusted(p, lt, "runtime")[:2], *adjusted(p, lt, "import-time")[:2],
                                                adjusted(p, lt, "runtime")[2] + adjusted(p, lt, "import-time")[2])
              if (R / p / "quiet.json").exists() else "(no timeouts to re-run)") for p in PROJ])
        row("Cost/mutant, warm (mean)", vals["warm"])
        row("Cost/mutant, warm (median)", vals["warmmed"])
        row("Cost/mutant, escalated (mean)", vals["escc"])
        row("Cost/mutant, fresh-routed (mean, n)", vals["fr"])
        row("Same-order null runs (VER-3)", vals["null"])
        row("Warm runs that set up a module/class/session fixture under a mutant", vals["hi"])
        row("Boundary teardown errors", vals["tde"])
        row("Audited pipeline wall time", vals["wall"])
        print()
    print("**Other verdicts**\n")
    print("| Metric | " + " | ".join(PROJ) + " |")
    print("|---|" + "---|" * len(PROJ))
    row("(b) naive vs (c), body", [f"{D[p]['summary']['b_vs_c_runtime'][0]}/{D[p]['summary']['b_vs_c_runtime'][1]}" for p in PROJ])
    row("(b) naive score flips, body", [D[p]["summary"]["b_flips_runtime"] for p in PROJ])
    row("(b) naive state leaks", [sum(v for k, v in D[p]["summary"]["labels_b"].items() if "LEAK" in k) for p in PROJ])
    row("(b) naive vs (c), import-time", [f"{D[p]['summary']['b_vs_c_import'][0]}/{D[p]['summary']['b_vs_c_import'][1]}" for p in PROJ])
    row("(c) vs (c') uninstrumented", [f"{D[p]['summary']['c_vs_cp']}/{D[p]['summary']['cp_n']}" for p in PROJ])
    for p in PROJ:
        pass
    v4 = []
    for p in PROJ:
        v = D[p]["ver4"]
        if not v:
            v4.append("-")
            continue
        conv = Counter(x["verdict"] for x in v["results"].values() if x["verdict"] != "survived")
        cost = sum(x["cost"] + x.get("null_cost", 0) for x in v["results"].values())
        v4.append(f"{v['checked']}/{v['survivors']} checked, {sum(conv.values())} changed "
                  f"({', '.join(f'{k} {n}' for k, n in conv.items()) or '-'}), {cost / 60:.1f} worker-min")
    row("VER-4 sampled (suite order or safe order, confirmed)", v4)
    fs = [D[p]["fresh_seq"] for p in PROJ]
    row("Cost/mutant, fresh-only (body, sequential, n=20)",
        [f"{statistics.mean(x['cost'] for x in f):.2f} s" if f else "-" for f in fs])
    row("Oracle wall time (pool 4)", [f"{D[p]['oracle']['elapsed'] / 60:.1f} min" for p in PROJ])
    print()
    print("**Verdict distributions (body + import-time)**\n")
    print("| | " + " | ".join(["a1", "a2", "a3", "b", "c"]) + " |")
    print("|---|---|---|---|---|---|")
    for p in PROJ:
        s = D[p]["summary"]
        print(f"| {p} | " + " | ".join(", ".join(f"{k} {v}" for k, v in sorted(s[f'verdicts_{k2}'].items()))
                                       for k2 in ["test", "run", "worker", "b", "c"]) + " |")
    print()
    print("**Timing (best of 3, idle machine)**\n")
    print("| | " + " | ".join(PROJ + (["dateutil"] if (R / "dateutil" / "timing-lite.json").exists() else [])) + " |")
    print("|---|" + "---|" * (len(PROJ) + 1))
    T = {p: D[p]["timing"] for p in PROJ}
    if (R / "dateutil" / "timing-lite.json").exists():
        T["dateutil"] = load("dateutil", "timing-lite.json")
    for k, lab in [("pytest_cli", "plain `pytest` (process total)"), ("harness_plain_a1", "harness, no instrumentation, a1"),
                   ("harness_plain_a2", "harness, no instrumentation, a2/a3"), ("instrumented_a1", "instrumented, no mutant, a1"),
                   ("instrumented_a2", "instrumented, no mutant, a2/a3"), ("coverage_a1", "coverage mode (a1)")]:
        vals = []
        for p, t in T.items():
            if not t or k not in t:
                vals.append("-")
                continue
            key = "total" if k == "pytest_cli" else "suite"
            vals.append(f"{best(t[k], key):.1f} s")
        row(lab, vals)
    vals = []
    for p, t in T.items():
        if t and "harness_plain_a1" in t:
            vals.append(f"{best(t['harness_plain_a1'], 'suite') / best(t['harness_plain_a2'], 'suite'):.1f}x")
        else:
            vals.append("-")
    row("a1 / a2 harness suite time", vals)
    vals = []
    for p, t in T.items():
        if t and "instrumented_a2" in t:
            vals.append(f"{best(t['instrumented_a2'], 'suite') / best(t['harness_plain_a2'], 'suite'):.2f}x")
        else:
            vals.append("-")
    row("instrumented / plain harness (a2)", vals)
    vals = []
    for p, t in T.items():
        vals.append(f"{best(t['harness_plain_a2'], 'startup'):.1f} / {best(t.get('instrumented_a2', t['harness_plain_a2']), 'startup'):.1f} s"
                    if t else "-")
    row("worker startup plain / instrumented", vals)
    print()
    for p in PROJ:
        b = D[p]["baseline"]["passes"]
        print(f"{p}: baseline no-mutant suite in one worker, pass1/pass2 seconds: " +
              ", ".join(f"{lt} {b[lt]['suite1']:.1f}/{b[lt]['suite2']:.1f}" for lt in LT))


if __name__ == "__main__":
    sys.exit(main())
