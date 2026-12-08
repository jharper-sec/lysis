"""PROTOTYPE (throwaway): print the macOS spike README's tables from results/ (from the Linux spike's report.py).

    python report.py > results/tables.md

The oracle verdict of a mutant is settled by majority over the oracle and its re-runs (analysis.json "reruns": the
analyze phase re-ran the oracle twice on every prop/oracle disagreement)."""
import json
import re
import statistics as st
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
R = HERE / "results"
PROJECTS = ["werkzeug", "cloudpickle", "conf"]
STRATA = ["child-only", "both", "import-child", "parent-only", "uncovered"]
VARS = ["prop-win", "prop"]
MECHS = ["none", "pgroup", "track", "resp"]


def cat(v):
    v = (v or "").split(" (")[0]
    return "killed" if v in ("killed-collection",) else v


def load(p, name):
    f = R / p / name
    return json.loads(f.read_text()) if f.exists() else None


def settled(row, rr):
    vs = [cat(row["oracle"])] + [cat(rr[k]) for k in ("oracle2", "oracle3") if rr and k in rr]
    c = Counter(vs).most_common()
    return c[0][0] if len(vs) == 1 or c[0][1] > 1 else vs[0]


def verdict_table():
    print("\n## Verdicts against the settled oracle, per stratum\n")
    print("| project | stratum | n | oracle (settled) | prop-win: agree | prop-win: missed kills | prop: agree "
          "| prop: disagreements |")
    print("|---|---|---|---|---|---|---|---|")
    tot = Counter()
    for p in PROJECTS:
        a = load(p, "analysis.json")
        if not a:
            continue
        rr = a.get("reruns") or {}
        rows = a["rows"]
        for s in STRATA + ["all"]:
            rs = [r for r in rows if s == "all" or r["stratum"] == s]
            if not rs:
                continue
            o = {r["id"]: settled(r, rr.get(r["id"])) for r in rs}
            w_ag = sum(cat(r.get("prop-win")) == o[r["id"]] for r in rs)
            w_mk = sum(o[r["id"]] == "killed" and cat(r.get("prop-win")) != "killed" for r in rs)
            pr_ag = sum(cat(r.get("prop")) == o[r["id"]] for r in rs)
            dis = [f"{r['id']} {cat(r.get('prop'))}/{o[r['id']]}" for r in rs if cat(r.get("prop")) != o[r["id"]]]
            dist = ", ".join(f"{k} {v}" for k, v in Counter(o.values()).most_common())
            name = f"**{s}**" if s == "all" else s
            print(f"| {p} | {name} | {len(rs)} | {dist} | {w_ag} | {w_mk} | {pr_ag} | {'; '.join(dis) or 0} |")
            if s == "all":
                tot.update(n=len(rs), w=w_ag, mk=w_mk, pr=pr_ag)
    print(f"\nTotal: {tot['n']} mutants; prop-win agrees on {tot['w']} ({tot['mk']} missed kills); "
          f"prop agrees on {tot['pr']}.")


def reruns():
    print("\n## Disagreement re-runs\n")
    for p in PROJECTS:
        a = load(p, "analysis.json")
        if not a:
            continue
        rows = {r["id"]: r for r in a["rows"]}
        for mid, rr in (a.get("reruns") or {}).items():
            r = rows[mid]
            print(f"- {p} {mid} ({r['stratum']}, {r['module']}:{r['line']} {r['op']}): oracle {cat(r['oracle'])}, "
                  f"re-runs {cat(rr.get('oracle2'))}/{cat(rr.get('oracle3'))}; prop {cat(r.get('prop'))}, "
                  f"prop fresh {cat(rr.get('prop_fresh'))}, prop clean warm {cat(rr.get('prop_warm_clean'))}")


def child_facts():
    print("\n## Children in the coverage run\n")
    print("| project | tests | tests with child reach | processes started | of them forks (no exec) | Python execs "
          "| grandchildren | not bootstrapped | points reached only in children | in both | at import, in children "
          "| parent only |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        b = load(p, "baseline.json")
        s = load(p, "sample.json")
        if not b:
            continue
        cs = b["child_cov"]["summary"]
        cov = b["coverage"]
        reach = sum(1 for c in cov.values() if c.get("child_reached") or c.get("child_reached_wf"))
        pop = ((s or {}).get("info") or {}).get("strata_population") or {}
        print(f"| {p} | {len(cov)} | {reach} | {cs['children']} | {cs['forked']} | {cs['python_spawns']} | "
              f"{cs['grandchildren']} | {cs['unbootstrapped']} | {pop.get('child-only', 0)} | {pop.get('both', 0)} | "
              f"{pop.get('import-child', 0)} | {pop.get('parent-only', 0)} |")


def run_stats():
    print("\n## Audited runs\n")
    print("| project | variant | mutants | wall s | cost/mutant median (warm) s | workers started | runs with a child "
          "activation | born-alive recycles | escalated | descendants killed at worker end |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        for v in VARS:
            d = load(p, f"audited-{v}.json")
            if not d:
                continue
            s_ = d["stats"]
            wc = [r["cost"] for r in d["results"].values() if r.get("path") == "warm"]
            esc = sum(n for k, n in s_.items() if k.startswith("escalated:"))
            print(f"| {p} | {v} | {len(d['results'])} | {d['elapsed']:.0f} | {st.median(wc) if wc else 0:.2f} | "
                  f"{s_.get('workers_started', 0)} | {s_.get('runs_child_activated', 0)} | "
                  f"{s_.get('recycle:confirm-failed', 0) + s_.get('recycle:child-born-alive', 0)} | {esc} | "
                  f"{s_.get('tree_leftover_procs', 0)} in {s_.get('tree_leftover_workers', 0)} workers |")


def tree_hashes():
    print("\n## Project tree (EXE-4)\n")
    for p in PROJECTS:
        f = R / p / "treehash.log"
        if f.exists():
            lines = [ln.split() for ln in f.read_text().splitlines() if ln.strip()]
            ch = [f"{ln[1]} {ln[2]} at {ln[0]}" for ln in lines if ln[-1] != ln[-2]]
            print(f"- {p}: {len(lines)} runs logged; changed the tree: {'; '.join(ch) or 'none'}")


def orphans():
    print("\n## EXE-7: processes alive after the worker or the supervisor is SIGKILLed (5 reps each)\n")
    print("Survivors: descendants found by following parent links / processes of the project's interpreter "
          "found by scanning the whole process table (a double-forked daemon is only found by the scan).\n")
    print("| project | tests | mechanism | kill worker: survivors (links / scan) | kill supervisor: survivors "
          "(links / scan) | worker outlived supervisor | example survivor |")
    print("|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        o = load(p, "orphans.json")
        if not o:
            continue
        sets = sorted({k.split(":", 1)[1].split("@")[1] if "@" in k else "" for k in o})
        for sfx in sets:
            for m in MECHS:
                key = m + (f"@{sfx}" if sfx else "")
                kw, ks = o.get(f"kill_worker:{key}"), o.get(f"kill_supervisor:{key}")
                if not kw:
                    continue
                f = lambda rs: (" ".join(str(x["survivors"]) for x in rs) + " / " +  # noqa: E731
                                " ".join(str(x.get("venv_survivors", "?")) for x in rs)) if rs else "—"
                ws = sum(x.get("worker_survived", False) for x in ks or [])
                ex = next((c for x in (kw or []) + (ks or []) for c in x["survivor_cmds"] + x.get("venv_survivor_cmds", [])), "")
                print(f"| {p} | {sfx or 'all child tests'} | {m} | {f(kw)} | {f(ks)} | {ws}/{len(ks or [])} | `{ex[-60:]}` |")


def crashes():
    print("\n## VER-1: what the supervisor sees, per way to die\n")
    vs = sorted(R.glob("probes/crashes-*.json"))
    if not vs:
        return
    data = {json.loads(f.read_text())["python"]: json.loads(f.read_text()) for f in vs}
    main = data[max(data, key=lambda v: tuple(map(int, v.split("."))))]
    print(f"Python {main['python']}, macOS {main['os']}. returncode as `subprocess` reports it; (+n) = crash reports "
          f"(.ips) ReportCrash wrote; time to death in seconds.\n")
    print("| way to die | direct | reaper (crash reports on) | reaper (default: exception ports nulled) | other versions (direct) |")
    print("|---|---|---|---|---|")
    for name, row in main["crashes"].items():
        others = "; ".join(f"{d['python']}: {d['crashes'][name]['direct']['rc']} ({d['crashes'][name]['direct']['elapsed_s']} s)"
                           for v, d in data.items()
                           if d is not main and name in d["crashes"] and "direct" in d["crashes"][name]
                           and d["crashes"][name]["direct"]["rc"] != row.get("direct", {}).get("rc"))

        def g(m):
            if m not in row:
                return "—"
            x = row[m]
            extra = " cap" if (x.get("report") or {}).get("memory_cap") else ""
            return f"{x['rc']} (+{x['new_crash_reports']}) {x['elapsed_s']} s{extra}"
        print(f"| {name} | {g('direct')} | {g('reaper+reports')} | {g('reaper')} | {others} |")
    if main.get("tree_memory"):
        print("\n4 children x 1 GB, cap 3 GB:\n")
        for k, v in main["tree_memory"].items():
            print(f"- {k}: worker rc {v['worker_rc']}, children {v['children (stdout, rc)'] or '(killed)'}, "
                  f"peak tree footprint {v['peak_tree_mb']} MB, cap fired {v['memory_cap']}, killed {v['killed_after_worker']}")


def floor():
    print("\n## PERF-6 / EXE-4: fresh-worker start-up to a collected suite (median of 5, quiet machine)\n")
    print("| project | stdlib / site-packages with bytecode | -B (s, CPU s) | cold lysis cache | warm lysis cache | cache files |")
    print("|---|---|---|---|---|---|")
    for p in PROJECTS:
        f = load(p, "floor.json")
        if not f:
            continue
        b = f["bytecode_shipped"]
        g = lambda k: f"{f[k]['median_s']:.2f} ({f[k]['cpu_median_s']:.2f})"  # noqa: E731
        print(f"| {p} | {b['stdlib'][0]}/{b['stdlib'][1]}, {b['purelib'][0]}/{b['purelib'][1]} | {g('off')} | {g('cold')} | "
              f"{g('warm')} | {f['cache_files']} |")


def forksafety():
    f = R / "probes" / "forksafety.json"
    if not f.exists():
        return
    d = json.loads(f.read_text())
    print("\n## EXE-3: what a forked child sees on macOS\n")
    print("| in the parent before fork | child does | child ends (default) | child ends (OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES) |")
    print("|---|---|---|---|")
    rows = {}
    for k, v in d["cases"].items():
        objc = "[OBJC" in k
        base = k.split(" [OBJC")[0]
        pre, child = base.split(" -> fork -> ")
        rows.setdefault((pre, child), {})[objc] = v["child"]
    for (pre, child), v in rows.items():
        print(f"| {pre} | {child} | {v.get(False)} | {v.get(True)} |")


def ins6():
    f = HERE / "conformance" / "swap" / "results-macos.json"
    if not f.exists():
        return
    d = json.loads(f.read_text())
    print("\n## INS-6 conformance (code swap vs inline guards), per CPython version, macOS arm64\n")
    print("| CPython | mutants | reach | INS violations | active differs from guard | swap hits 0 | stale live |")
    print("|---|---|---|---|---|---|---|")
    for v, rep in d.items():
        s = rep["summary"]
        print(f"| {rep['python']} | {s['mutants']} | {', '.join(f'{k} {n}' for k, n in sorted(s['reach'].items()))} | "
              f"{s['ins_violations']} | {s['active_differs']} | {s['hits_swap_zero']} | {s['stale_live']} |")


def conformance():
    a = load("conf", "analysis.json")
    if not a:
        return
    src = (HERE / "conformance" / "childpkg" / "__init__.py").read_text().splitlines()
    fn, cur = {}, None
    for i, line in enumerate(src, 1):
        m = re.match(r"def (\w+)", line)
        if m:
            cur = m.group(1)
        fn[i] = cur
    print("\n## Conformance, per launch style (2 mutants each)\n")
    print("| case | prop-win | prop | oracle | prop path | prop: children / hit / born alive, how started |")
    print("|---|---|---|---|---|---|")
    g = {}
    for r in a["rows"]:
        g.setdefault(fn.get(r["line"]) or "(module level)", []).append(r)
    for f, rs in g.items():
        j = lambda k: "/".join(sorted({cat(r.get(k)) for r in rs}))  # noqa: E731
        def chf(c):
            how = ",".join(f"{k}" for k in sorted(c.get("spawn_how") or {}))
            return (f"{c.get('children')}/{c.get('child_hit_procs', 0) + c.get('fork_hit_procs', 0)}/"
                    f"{c.get('born_alive')} {how}".strip())
        ch = "; ".join(sorted({chf(r["prop_child"]) for r in rs if r.get("prop_child")}))
        print(f"| {f} | {j('prop-win')} | {j('prop')} | {j('oracle')} | "
              f"{'/'.join(sorted({str(r.get('prop_path')) for r in rs}))} | {ch} |")


if __name__ == "__main__":
    ins6()
    verdict_table()
    reruns()
    conformance()
    child_facts()
    run_stats()
    tree_hashes()
    orphans()
    crashes()
    forksafety()
    floor()
