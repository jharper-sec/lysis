"""PROTOTYPE: markdown tables for the README from results/<project>/*.json."""
import json
import statistics as st
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = ["mit", "dateutil", "werkzeug", "conn", "pint"]


def load(p, fn):
    f = HERE / "results" / p / fn
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def med(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else float("nan")


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def shapes():
    rows = []
    for p in PROJ:
        m = load(p, "mutants.json")
        if not m:
            continue
        i = m["info"]
        sh = i["shapes"]
        b = i["body"]
        g = lambda *ks: sum(v for k, v in sh.items() if any(k == x or k.startswith(x) for x in ks))  # noqa: E731
        rows.append([p, b, f"{g('def/top', 'def/method') * 100 // b}%", g("def/top/gen", "def/method/gen"),
                     g("def/nested"), g("lambda"), g("genexpr", "comprehension"), i["mismatch"], i["freevars_change"],
                     len(i["guard_errors"])])
    return table(["project", "body mutants", "top-level def / method", "… of which generator fns (top/method)",
                  "nested def", "lambda", "genexpr", "unpairable code trees", "closure layout changed",
                  "modules guards can't instrument"], rows)


def agreement():
    rows = []
    for p in PROJ:
        s = load(p, "summary.json")
        if not s:
            continue
        gs, gc_, sc = s["guard_vs_swap|all"], s["guard_vs_c|all"], s["swap_vs_c|all"]
        gn = s["guard_vs_swap|nested-etc"]
        rows.append([p, gs["n"], f"{gs['dis']} ({gs['flips']})", f"{gn['dis']}/{gn['n']}",
                     f"{gc_['dis']}/{gc_['n']} ({gc_['flips']})", f"{sc['dis']}/{sc['n']} ({sc['flips']})",
                     s["warm_guard_vs_warm_swap"],
                     f"{s['act_cmp'].get('equal', 0)}/{sum(v for k, v in s['act_cmp'].items() if k != 'None')}",
                     ", ".join(f"{k} {v}" for k, v in s["labels_swap"].items()) or "–"])
    return table(["project", "mutants", "guard≠swap final (flips)", "… nested-etc stratum", "guard≠oracle (flips)",
                  "swap≠oracle (flips)", "warm verdict differs", "activation counts equal", "swap disagreement labels"],
                 rows)


def reach():
    rows = []
    for p in PROJ:
        a = load(p, "analysis.json")
        if not a:
            continue
        rs = a["rows"]
        c = Counter(r["reach"] for r in rs)
        nested = [r for r in rs if r["stratum"] == "nested-etc"]
        cn = Counter(r["reach"] for r in nested)
        rows.append([p, c.get("direct", 0), c.get("via-enclosing", 0), c.get("unreachable", 0),
                     c.get("module-not-loaded", 0) + c.get("build-error", 0) + c.get("unswappable", 0),
                     c.get(None, 0), f"{cn.get('direct', 0)} / {cn.get('via-enclosing', 0)}",
                     sum(1 for r in rs if r["stale"]), sum(1 for r in rs if r["born"]),
                     sum(r["born"] or 0 for r in rs), sum(1 for r in rs if r["born_gens"]),
                     sum(1 for r in rs if r["pre_gens"])])
    return table(["project", "direct", "via enclosing fn", "unreachable", "not loaded / build error",
                  "no swap report (warm timeout/crash)", "nested-etc: direct / via", "runs with stale live fn",
                  "runs creating closures under the mutant", "closures reverted", "runs leaving live generators",
                  "runs with pre-existing generators"], rows)


def costs():
    rows = []
    for p in PROJ:
        row = [p]
        for v in ("guard", "swap"):
            a = load(p, f"audited-{v}.json")
            if not a:
                row += ["-", "-"]
                continue
            warm = [r for r in a["results"].values() if r["path"] == "warm"]
            row += [f"{med([r['cost'] for r in warm]) * 1000:.0f} ms", f"{a['elapsed']:.0f} s"]
        a = load(p, "audited-swap.json")
        if a:
            sw = [((r.get("warm") or {}).get("swap") or {}) for r in a["results"].values() if r["path"] == "warm"]
            sw = [x for x in sw if x.get("activate_s") is not None]
            row += [f"{med([x.get('build_s') for x in sw]) * 1000:.0f}", f"{med([x.get('scan_s') for x in sw]) * 1000:.0f}",
                    f"{med([x.get('activate_s') for x in sw]) * 1000:.0f}", f"{med([x.get('revert_s') for x in sw]) * 1000:.0f}"]
            idx = next(((w.get("freeze") or {}).get("index") for w in a["warmup"] if (w.get("freeze") or {}).get("index")), None)
            row += [f"{idx['functions']} / {idx['elapsed'] * 1000:.0f} ms" if idx else "-"]
        rows.append(row)
    return table(["project", "guard: warm cost/mutant (median)", "guard: run wall", "swap: warm cost/mutant (median)",
                  "swap: run wall", "build ms", "heap scan ms", "activate ms (incl. scan)", "revert ms",
                  "index at freeze: functions / time"], rows)


def timing():
    rows = []
    for p in PROJ:
        t = load(p, "timing.json")
        if not t:
            continue
        best = {k: min(x["suite"] for x in t[k]) for k in ("plain", "guard", "swap")}
        su = {k: min(x["startup"] for x in t[k]) for k in ("plain", "guard", "swap")}
        r = [p, f"{best['plain']:.2f} s", f"{best['guard'] / best['plain']:.2f}×", f"{best['swap'] / best['plain']:.2f}×",
             f"{su['plain']:.1f} / {su['guard']:.1f} / {su['swap']:.1f} s"]
        g = t.get("guardcost")
        r.append(f"{med([x['rt'] for x in g['rows']]) * 1000:.1f}" if g else "-")
        for k in ("swapcost_frozen", "swapcost_frozen_lean", "swapcost_unfrozen"):
            if k in t:
                rr = t[k]["rows"]
                r.append(f"{med([x['rt'] for x in rr]) * 1000:.1f} (build {med([x['build_s'] for x in rr]) * 1000:.0f}, "
                         f"scan {med([x['scan_s'] for x in rr]) * 1000:.1f}, revert {med([x['revert_s'] for x in rr]) * 1000:.1f})")
            else:
                r.append("-")
        rows.append(r)
    return table(["project", "suite, plain harness (best of 3)", "guard, no mutant", "swap, no mutant",
                  "startup plain / guard / swap", "guard switch round trip ms", "swap round trip ms, frozen index",
                  "… lean", "… no freeze"], rows)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    which = sys.argv[1:] or ["shapes", "agreement", "reach", "costs", "timing"]
    for w in which:
        print(f"\n### {w}\n")
        print(globals()[w]())
