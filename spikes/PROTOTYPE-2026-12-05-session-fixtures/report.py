"""PROTOTYPE: tables for the README from results/<project>/*.json. Usage: python report.py [section ...]"""
import json
import statistics as st
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run_session import cat, flip, prev_json  # noqa: E402

R = HERE / "results"
MAIN = ["dot", "pint", "conn"]
VARS = ["a3raw", "a3nowarm", "a3", "a3route", "a2"]


def load(p, fn):
    f = R / p / fn
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def mean(xs):
    xs = [x for x in xs if x is not None]
    return st.mean(xs) if xs else None


def med(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None


def fmt_s(x, unit="s"):
    if x is None:
        return "-"
    if unit == "ms":
        return f"{1000 * x:.0f} ms"
    return f"{x:.1f} s" if x < 100 else f"{x:.0f} s"


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def setup_table():
    rows = []
    keys = [("population", "Mutant population"), ("body_covered", "Covered body points"),
            ("body_reached_during_collection", "Body points reached during collection (EXE-1)"),
            ("body_sess_setup", "Body points run during session-fixture set-up"),
            ("body_sess_only", "... only there"), ("body_sess_also", "... and also in tests"),
            ("body_sess_teardown", "Body points run during session-fixture teardown"),
            ("import_time_reached_in_sess_setup", "Import-time points run during session set-up")]
    data = {p: load(p, "strata.json") for p in MAIN + ["guardian"]}
    for k, name in keys:
        rows.append([name] + [data[p].get(k, "-") if data[p] else "-" for p in MAIN + ["guardian"]])
    for p in MAIN:
        s = load(p, "sample.json")["info"]
        rows_s = s
    rows.append(["Sample (seed)"] + [
        (lambda s: f"{s['sampled_sess']} sess + {s['sampled_other']} other + {s['sampled_import_time']} import-time "
                   f"({s['seed']})")(load(p, "sample.json")["info"]) for p in MAIN] + ["(swapped out)"])
    return table(["", "dot", "pint", "conn", "guardian (dropped)"], rows)


def variant_rows(p):
    an = load(p, "analysis.json")
    if not an:
        return None
    rows = an["rows"]
    dis = {r["id"]: r for r in an["disagreements"]}
    out = {}
    for v in VARS:
        a = load(p, f"audited-{v}.json")
        if not a:
            continue
        res = a["results"]
        stats = a["stats"]
        d = {}
        for stt in ["sess-also", "other", "body", "import-time"]:
            rs = [r for r in rows if r.get(v) is not None and
                  ((r["region"] == "runtime") if stt == "body" else r["stratum"] == stt)]
            n = len(rs)
            nd = sum(1 for r in rs if r[v] != r["c"])
            nf = sum(1 for r in rs if flip(r[v], r["c"]))
            leaks = sum(1 for r in rs if r["id"] in dis and
                        any(x in (dis[r["id"]].get(f"label_{v}") or "") for x in ("LEAK", "SESSION-SET-UP")))
            d[stt] = (n, nd, nf, leaks)
        warm = [r for r in res.values() if r["path"] == "warm"]
        esc = [r for r in res.values() if r["path"] == "warm->fresh"]
        rout = [r for r in res.values() if r["path"] == "fresh-routed"]
        notact = sum(1 for r in res.values() if (r.get("warm") or {}).get("verdict") == "not activated")
        sess_not_act = sum(1 for r in res.values() if (r.get("warm") or {}).get("verdict") == "not activated"
                           and r.get("stratum") == "sess-also")
        d["esc"] = dict(Counter(r["escalation"] for r in esc))
        d["recycles"] = {k.split(":", 1)[1]: n for k, n in stats.items() if k.startswith("recycle:")}
        d["routed"] = {k.split(":", 1)[1]: n for k, n in stats.items() if k.startswith("routed:")}
        d["notact"] = (notact, sess_not_act)
        d["cost_warm"] = (mean([r["cost"] for r in warm]), med([r["cost"] for r in warm]))
        d["cost_esc"] = mean([r["cost"] for r in esc])
        d["cost_rout"] = mean([r["cost"] for r in rout])
        d["n_paths"] = (len(warm), len(esc), len(rout))
        d["gc"] = (mean([(r.get("warm") or {}).get("gc_elapsed") for r in res.values()]),
                   sum(len((r.get("warm") or {}).get("unraisable") or []) for r in res.values()))
        d["warmup"] = (len(a.get("warmup", [])), mean([w["elapsed"] for w in a.get("warmup", [])]))
        d["workers"] = a.get("warm_workers_started")
        d["sess_under_mutant"] = stats.get("runs_with_session_setup_under_mutant", 0)
        d["ver8"] = (stats.get("ver8_confirmations", 0), stats.get("ver8_reverted", 0),
                     stats.get("ver8_confirmed_timeout", 0), stats.get("ver8_env_stall", 0))
        d["elapsed"] = a["elapsed"]
        d["total_cost"] = sum(r["cost"] for r in res.values())
        out[v] = d
    return out


def variants_table(p):
    vr = variant_rows(p)
    if not vr:
        return f"(no analysis for {p})"
    vs = [v for v in VARS if v in vr]
    f = lambda t: f"{t[1]}/{t[0]} (flips {t[2]}, leaks {t[3]})"  # noqa: E731
    rows = [
        ["(a) vs (c), session-set-up body"] + [f(vr[v]["sess-also"]) for v in vs],
        ["(a) vs (c), other body"] + [f(vr[v]["other"]) for v in vs],
        ["(a) vs (c), import-time"] + [f(vr[v]["import-time"]) for v in vs],
        ["warm / escalated / fresh-routed mutants"] + ["%d / %d / %d" % vr[v]["n_paths"] for v in vs],
        ["Escalations by reason"] + [", ".join(f"{k} {n}" for k, n in vr[v]["esc"].items()) or "0" for v in vs],
        ["Routed fresh"] + [", ".join(f"{k} {n}" for k, n in vr[v]["routed"].items()) or "0" for v in vs],
        ["Warm *not activated* (of which session-set-up)"] + ["%d (%d)" % vr[v]["notact"] for v in vs],
        ["Runs that set up a session fixture under a mutant"] + [vr[v]["sess_under_mutant"] for v in vs],
        ["Recycles by reason"] + [", ".join(f"{k} {n}" for k, n in vr[v]["recycles"].items()) or "0" for v in vs],
        ["Warm workers started / warm-ups (mean cost)"] + [
            f"{vr[v]['workers']} / {vr[v]['warmup'][0]} ({fmt_s(vr[v]['warmup'][1])})" for v in vs],
        ["Cost/mutant warm, mean (median)"] + [
            f"{fmt_s(vr[v]['cost_warm'][0], 'ms')} ({fmt_s(vr[v]['cost_warm'][1], 'ms')})" for v in vs],
        ["Cost/mutant escalated, mean"] + [fmt_s(vr[v]["cost_esc"]) for v in vs],
        ["Cost/mutant fresh-routed, mean"] + [fmt_s(vr[v]["cost_rout"]) for v in vs],
        ["Boundary gc.collect(), mean / unraisables"] + [
            (f"{fmt_s(vr[v]['gc'][0], 'ms')} / {vr[v]['gc'][1]}" if vr[v]["gc"][0] is not None else "off") for v in vs],
        ["VER-8 confirmations (reverted / confirmed / env)"] + ["%d (%d / %d / %d)" % vr[v]["ver8"] for v in vs],
        ["Total worker cost / wall time"] + [f"{fmt_s(vr[v]['total_cost'])} / {fmt_s(vr[v]['elapsed'])}" for v in vs],
    ]
    return table([p] + vs, rows)


def other_table():
    rows = []
    for p in MAIN:
        o = load(p, "oracle.json")
        c = load(p, "cprime.json")
        an = load(p, "analysis.json")
        oc = [v["cost"] for v in o["results"].values()] if o else []
        rows.append([p, f"{an and load(p, 'summary.json')['c_vs_cp']}/{an and load(p, 'summary.json')['cp_n']}",
                     fmt_s(mean(oc)), fmt_s(o["elapsed"]) if o else "-",
                     dict(Counter(cat(v["verdict"]) for v in o["results"].values())) if o else "-"])
    return table(["project", "(c) vs (c')", "oracle cost/mutant", "oracle wall (pool 4)", "(c) verdicts"], rows)


def prev_c_star():
    o = prev_json("star", "oracle.json")["results"]
    q = prev_json("star", "quiet.json")["rows"]
    c = {mid: cat(v["verdict"]) for mid, v in o.items()}
    for mid, row in q.items():
        if "c" in row:
            c[mid] = cat(row["c"]["verdict"])
    return c


def pool_table():
    c = prev_c_star()
    rows = []
    for n in (1, 2, 4, 8):
        for mon in ("off", "on"):
            a = load("star", f"audited-a3-p{n}-{mon}.json")
            if not a:
                continue
            res, s = a["results"], a["stats"]
            first_to = s.get("ver8_confirmations", 0)
            warm_to = sum(1 for r in res.values() if (r.get("warm") or {}).get("verdict") == "timeout")
            final_to = sum(1 for r in res.values() if cat(r["final"]["verdict"]) == "timeout")
            env = sum(1 for r in res.values() if "environment" in r["final"]["verdict"])
            dis = [mid for mid, r in res.items() if cat(r["final"]["verdict"]) != c.get(mid)]
            fl = [mid for mid in dis if flip(cat(res[mid]["final"]["verdict"]), c.get(mid))]
            m = a.get("monitor") or {}
            rows.append([n, mon, f"{warm_to} warm + {first_to} fresh", final_to, env,
                         s.get("ver8_reverted", 0), f"{len(dis)} ({len(fl)} flips)",
                         m.get("peak_time_wait", "-"), f"{m.get('waits', 0)} / {fmt_s(m.get('waited', 0))}",
                         fmt_s(a["elapsed"])])
    return table(["pool", "monitor", "timeouts before VER-8", "timeouts after", "env stalls",
                  "reverted by VER-8", "vs previous (c)", "peak loopback TIME_WAIT", "monitor waits / time",
                  "wall time"], rows)


def order_table():
    rows = []
    for p in ["dot", "conn", "fsa"]:
        a = load(p, "audited-a3-suite.json")
        b = load(p, "audited-a3-ff.json")
        if not (a and b):
            continue
        ka = {m: r for m, r in a["results"].items() if cat(r["final"]["verdict"]) == "killed"}
        kb = {m: r for m, r in b["results"].items() if cat(r["final"]["verdict"]) == "killed"}
        both = sorted(set(ka) & set(kb))
        wa = [ka[m]["cost"] for m in both if ka[m]["path"] == "warm" and kb[m]["path"] == "warm"]
        wb = [kb[m]["cost"] for m in both if ka[m]["path"] == "warm" and kb[m]["path"] == "warm"]
        ta = [ka[m]["warm"]["tests_run"] for m in both if ka[m]["path"] == "warm" and kb[m]["path"] == "warm"]
        tb = [kb[m]["warm"]["tests_run"] for m in both if ka[m]["path"] == "warm" and kb[m]["path"] == "warm"]
        fa = [ka[m]["cost"] for m in both if ka[m]["path"] != "warm"]
        fb = [kb[m]["cost"] for m in both if kb[m]["path"] != "warm"]
        rows.append([p, len(both), f"{fmt_s(mean(wa), 'ms')} / {fmt_s(mean(wb), 'ms')}",
                     f"{sum(wa) / max(1e-9, sum(wb)):.2f}x", f"{mean(ta):.1f} / {mean(tb):.1f}",
                     f"{sum(fa) / max(1e-9, sum(fb)):.2f}x" if fb else "-",
                     f"{fmt_s(a['elapsed'])} / {fmt_s(b['elapsed'])}",
                     sum(1 for m in a["results"] if cat(a["results"][m]["final"]["verdict"])
                         != cat(b["results"][m]["final"]["verdict"]))])
    return table(["project", "killed in both", "warm cost per kill, suite / fastest-first", "ratio (warm)",
                  "tests run to kill, suite / ff", "ratio (fresh paths)", "pipeline wall time", "verdicts differing"],
                 rows)


def timing_table():
    rows = []
    for p in MAIN + ["star", "fsa"]:
        t = load(p, "timing.json")
        if not t:
            continue
        best = lambda k, f="suite": min(x[f] for x in t[k]) if k in t else None  # noqa: E731
        rows.append([p, fmt_s(best("pytest_cli", "total")), fmt_s(best("harness_plain_a3")),
                     fmt_s(best("instrumented_a3")), fmt_s(best("coverage_attrib")),
                     f"{best('instrumented_a3') / best('harness_plain_a3'):.2f}x",
                     f"{best('coverage_attrib') / best('instrumented_a3'):.2f}x"])
    return table(["project", "plain pytest (process)", "harness a3, no instrumentation", "instrumented, no mutant",
                  "coverage + fixture attribution", "instrumented / plain harness", "coverage / instrumented"], rows)


if __name__ == "__main__":
    secs = sys.argv[1:] or ["setup", "variants", "other", "pool", "order", "timing"]
    for s in secs:
        print(f"\n### {s}\n")
        if s == "variants":
            for p in MAIN:
                print(variants_table(p) + "\n")
        else:
            print(globals()[f"{s}_table"]())
