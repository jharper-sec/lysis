"""PROTOTYPE: verdicts.json, trust report (VER-9), mutation-testing-elements (CI-4), explain (UX-3)."""
import json
import statistics
from collections import Counter
from pathlib import Path

MTE = {"killed (assertion)": "Killed", "killed (exception)": "Killed", "killed (collection)": "Killed",
       "survived": "Survived", "no coverage": "NoCoverage", "not activated": "NoCoverage",
       "unviable": "RuntimeError", "timeout": "Timeout", "suspect": "Ignored"}


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0


def write(pl):
    res = Path(pl.res)
    recs = []
    for m in pl.mutants:
        r = dict(pl.records.get(m["id"], {}))
        r["mutant"] = m
        r["plan"] = pl.plans.get(m["id"])
        recs.append(r)
    (res / "verdicts.json").write_text(json.dumps(recs, indent=1, default=str))

    verdicts = Counter(r.get("verdict", "MISSING") for r in recs)
    by_path = Counter((r.get("path", "?"), r.get("verdict")) for r in recs)
    detected = sum(v for k, v in verdicts.items() if k.startswith("killed") or k in ("unviable", "timeout"))
    scored = detected + verdicts.get("survived", 0)
    crashes = sum(v for k, v in verdicts.items() if k.startswith("crashed") or k.startswith("tool error"))
    trust = dict(
        fingerprint=dict(tool="lysis-e2e-prototype", tier="default", python=_py(pl), platform=_plat(),
                         seed=pl.seed, sample=pl.sample),
        verdicts=dict(verdicts), by_path={f"{a} / {b}": n for (a, b), n in sorted(by_path.items(), key=str)},
        score=dict(detected=detected, survived=verdicts.get("survived", 0),
                   mutation_score=round(detected / scored, 4) if scored else None),
        gates=dict(crashes_or_tool_errors=crashes, suspect=verdicts.get("suspect", 0),
                   fail_run=bool(crashes)),  # VER-2: any crash or tool error fails the run by default
        baseline=dict(tests=len(pl.base["order"]), passing=len(pl.base["passing"]), flaky=pl.base["flaky"],
                      nonrerunnable=sorted(pl.base["nonrerunnable"]), order_safe=pl.base["order_safe"],
                      order_unsafe_tests=pl.base["order_unsafe_tests"], warmup=pl.base["warmup"],
                      fresh_startup_s=round(pl.base["fresh_startup"], 3)),
        sections={k: dict(v) for k, v in pl.trust.items()},
        warm_starts=pl.trust_lists.get("warm starts", []),
        boundary_gc_ms=dict(median=round(statistics.median(pl.trust_lists["boundary gc ms"]), 3),
                            p95=round(_pct(pl.trust_lists["boundary gc ms"], .95), 3))
        if pl.trust_lists.get("boundary gc ms") else None,
        swap_ms=dict(median=round(statistics.median(pl.trust_lists["swap ms"]), 3),
                     p95=round(_pct(pl.trust_lists["swap ms"], .95), 3)) if pl.trust_lists.get("swap ms") else None,
        perf7=_perf7(pl),
        resource_monitor_waits=pl.monitor_waits,
        containment="process group per worker (EXE-7 degraded mode; responsibility reaper not built here)",
        crash_ports=pl.ports, tree=pl.tree,
        timing=dict(total_s=round(pl.total_wall, 1), execute_s=round(pl.exec_wall, 1),
                    coverage_s=round(pl.cov_wall, 2)),
    )
    (res / "trust-report.json").write_text(json.dumps(trust, indent=1, default=str))
    (res / "trust-report.md").write_text(_md(trust))
    (res / "mte.json").write_text(json.dumps(_mte(pl, recs), indent=1))


def _perf7(pl):
    sizes = [len(p["tests"]) for m, p in ((m, pl.plans[m["id"]]) for m in pl.mutants) if m["kind"] != "body"]
    whole = sum(1 for m in pl.mutants if m["kind"] != "body" and "whole suite" in pl.plans[m["id"]]["reason"])
    n = len(pl.base["passing"])
    if not sizes:
        return None
    return dict(import_time_mutants=len(sizes), whole_suite_fallbacks=whole,
                median_selected=statistics.median(sizes), mean_fraction=round(sum(sizes) / len(sizes) / n, 3),
                empty_selections=sum(1 for s in sizes if s == 0))


def _py(pl):
    return "CPython 3.14 (Homebrew framework build)"


def _plat():
    import platform
    return f"{platform.system()} {platform.release()} {platform.machine()}"


def _md(t):
    lines = ["# Trust report (VER-9)", "", "```", json.dumps(t["fingerprint"]), "```", "",
             "## Verdicts", "", "| verdict | n |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(t["verdicts"].items(), key=lambda kv: -kv[1])]
    lines += ["", f"Score: {t['score']}", f"Gates: {t['gates']}", "", "## By path", "", "| path / verdict | n |",
              "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in t["by_path"].items()]
    lines += ["", "## Baseline (VER-7)", "", "```", json.dumps(t["baseline"], indent=1), "```", ""]
    for sec, d in sorted(t["sections"].items()):
        lines += [f"## {sec}", ""] + [f"- {k}: {v}" for k, v in sorted(d.items(), key=lambda kv: -kv[1])] + [""]
    for k in ("perf7", "boundary_gc_ms", "swap_ms", "resource_monitor_waits", "containment", "crash_ports", "tree",
              "timing"):
        lines += [f"## {k}", "", "```", json.dumps(t[k], indent=1, default=str), "```", ""]
    return "\n".join(lines)


def _mte(pl, recs):
    files = {}
    for r in recs:
        m = r["mutant"]
        f = files.setdefault(m["path"], {"language": "python",
                                         "source": (Path(pl.p["root"]) / m["path"]).read_text(), "mutants": []})
        v = r.get("verdict", "")
        f["mutants"].append({
            "id": m["id"], "mutatorName": m["op"], "replacement": m["replacement"],
            "location": {"start": {"line": m["lineno"], "column": m["col"] + 1},
                         "end": {"line": m["end_lineno"], "column": m["end_col"] + 1}},
            "status": MTE.get(v, "RuntimeError"), "statusReason": v})
    return {"schemaVersion": "2", "thresholds": {"high": 80, "low": 60}, "files": files}


def explain(results_dir, mid):
    recs = json.loads((Path(results_dir) / "verdicts.json").read_text())
    for r in recs:
        if r["id"] == mid:
            m = r["mutant"]
            print(f"mutant {mid}  {m['path']}:{m['lineno']}  in {m['scope']}  ({m['kind']})")
            print(f"  - {m['original']}\n  + {m['replacement']}      [{m['op']}]")
            print(f"verdict: {r.get('verdict')}   path: {r.get('path')}")
            print(f"plan: {r['plan']['path']} - {r['plan']['reason']} ({len(r['plan']['tests'])} tests)")
            for step in r["trail"]:
                print("  *", json.dumps(step, default=str)[:400])
            return
    print("no such mutant")
