"""PROTOTYPE (throwaway): print the README's tables from results/<project>/*.json.

The oracle verdict of a mutant is settled by majority over the oracle and its re-runs (analysis.json "reruns": the
analyze phase re-ran the oracle twice on every prop/oracle disagreement)."""
import json
import statistics as st
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
R = HERE / "results"
PROJECTS = ["werkzeug", "cloudpickle", "pebble", "conf"]
STRATA = ["child-only", "both", "import-child", "parent-only", "uncovered"]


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
    print("| project | stratum | n | oracle (settled) | v0.8 swap: agree | swap: missed kills | swap: 'no coverage' "
          "| prop: agree | prop: disagreements | prop kills resting on child-only activation |")
    print("|---|---|---|---|---|---|---|---|---|---|")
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
            sw_ag = sum(cat(r["swap"]) == o[r["id"]] for r in rs)
            sw_mk = sum(o[r["id"]] == "killed" and cat(r["swap"]) != "killed" for r in rs)
            sw_nc = sum(cat(r["swap"]) == "no coverage" for r in rs)
            pr_ag = sum(cat(r["prop"]) == o[r["id"]] for r in rs)
            dis = [f"{r['id']} {cat(r['prop'])}/{o[r['id']]}" for r in rs if cat(r["prop"]) != o[r["id"]]]
            co = sum(1 for r in rs if cat(r["prop"]) == "killed" and r.get("prop_path") == "warm"
                     and not (r.get("prop_act") or [0, 0])[0] and (r.get("prop_act") or [0, 0])[1])
            dist = ", ".join(f"{k} {v}" for k, v in Counter(o.values()).most_common())
            name = f"**{s}**" if s == "all" else s
            print(f"| {p} | {name} | {len(rs)} | {dist} | {sw_ag} | {sw_mk} | {sw_nc} | {pr_ag} | "
                  f"{'; '.join(dis) or 0} | {co} |")
            if s == "all":
                tot.update(n=len(rs), sw=sw_ag, pr=pr_ag, mk=sw_mk, nc=sw_nc, co=co)
    print(f"\nTotal: {tot['n']} mutants; v0.8 swap agrees on {tot['sw']} ({tot['mk']} missed kills, "
          f"{tot['nc']} 'no coverage'); prop agrees on {tot['pr']}; {tot['co']} prop kills rest on child-only evidence.")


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
                  f"re-runs {cat(rr.get('oracle2'))}/{cat(rr.get('oracle3'))}; prop {cat(r['prop'])}, "
                  f"prop fresh {cat(rr.get('prop_fresh'))}, prop clean warm {cat(rr.get('prop_warm_clean'))}")


def child_facts():
    print("\n## Children in the coverage run (prop's child-aware coverage)\n")
    print("| project | tests | tests that spawn | tests with child reach | Python children | grandchildren "
          "| not bootstrapped | points reached only in children | in both | at import, in children | parent only |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        b = load(p, "baseline.json")
        s = load(p, "sample.json")
        if not b:
            continue
        cc = b["child_cov"]
        cov = b["coverage"]
        reach = sum(1 for c in cov.values() if c.get("child_reached"))
        pop = ((s or {}).get("info") or {}).get("strata_population") or {}
        print(f"| {p} | {len(cov)} | {cc.get('tests_with_children')} | {reach} | {cc['summary']['python_spawns']} | "
              f"{cc['summary']['grandchildren']} | {cc['summary']['unbootstrapped']} | {pop.get('child-only', 0)} | "
              f"{pop.get('both', 0)} | {pop.get('import-child', 0)} | {pop.get('parent-only', 0)} |")


def run_stats():
    print("\n## Audited runs\n")
    print("| project | variant | mutants | wall s | cost/mutant median / mean s (covered) | workers started | recycles: child born "
          "alive | runs with a child activation | unbootstrapped Python children (runs) | descendants left at worker "
          "end (killed by job) |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        for v in ("swap", "prop", "prop-norecycle"):
            d = load(p, f"audited-{v}.json")
            if not d:
                continue
            st_ = d["stats"]
            wc = [r["cost"] for r in d["results"].values() if r.get("path") != "none"]
            print(f"| {p} | {v} | {len(d['results'])} | {d['elapsed']:.0f} | {st.median(wc) if wc else 0:.1f} / {st.mean(wc) if wc else 0:.1f} | "
                  f"{st_.get('workers_started', 0)} | {st_.get('recycle:child-born-alive', 0)} | "
                  f"{st_.get('runs_child_activated', 0)} | {st_.get('runs_unbootstrapped_python_child', 0)} | "
                  f"{st_.get('job_leftover_procs', 0)} in {st_.get('job_leftover_workers', 0)} workers |")


def orphans():
    print("\n## EXE-7: descendants alive after the worker or supervisor is killed (5 reps each)\n")
    print("| project | kill worker, no job | kill worker, job | kill supervisor, no job | kill supervisor, job |")
    print("|---|---|---|---|---|")
    for p in PROJECTS:
        o = load(p, "orphans.json")
        if not o:
            continue
        f = lambda k: " ".join(str(x["survivors"]) for x in o[k])  # noqa: E731
        print(f"| {p} | {f('kill_worker_nojob')} | {f('kill_worker_job')} | {f('kill_supervisor_nojob')} | "
              f"{f('kill_supervisor_job')} |")


def timing():
    print("\n## Timing (best of 3; one other analysis process was running)\n")
    print("| project | tests timed (those with child reach) | suite: no bootstrap / bootstrap s | per child ms | mut-mode module build "
          "/ plain compile ms | coverage in worker / + children s | child start-up: no token / token (off) ms |")
    print("|---|---|---|---|---|---|---|")
    for p in PROJECTS:
        t = load(p, "timing.json")
        if not t:
            continue
        g = lambda k, f="{:.2f}": f.format(t[k]) if t.get(k) is not None else "—"  # noqa: E731
        print(f"| {p} | {t['tests']} | {t['plain']['best']:.2f} / {t['children']['best']:.2f} | "
              f"{t['per_child_ms']:.1f} | {g('mut_build_ms_median', '{:.1f}')} / {g('plain_compile_ms_median', '{:.1f}')} | "
              f"{g('guard_plain')} / {g('guard_children')} | {t['startup_plain_ms']:.1f} / {t['startup_boot_ms']:.1f} |")


def conformance():
    a = load("conf", "analysis.json")
    if not a:
        return
    import re
    src = (HERE / "conformance" / "childpkg" / "__init__.py").read_text().splitlines()
    fn, cur = {}, None
    for i, line in enumerate(src, 1):
        m = re.match(r"def (\w+)", line)
        if m:
            cur = m.group(1)
        fn[i] = cur
    print("\n## Conformance, per launch style (2 mutants each)\n")
    print("| case | v0.8 swap | prop | oracle | prop path | activations parent/child |")
    print("|---|---|---|---|---|---|")
    g = {}
    for r in a["rows"]:
        g.setdefault(fn.get(r["line"]) or "(module level)", []).append(r)
    for f, rs in g.items():
        j = lambda k: "/".join(sorted({cat(r[k]) for r in rs}))  # noqa: E731
        acts = "; ".join(f"{(r.get('prop_act') or [None, None])[0]}/{(r.get('prop_act') or [None, None])[1]}" for r in rs)
        print(f"| {f} | {j('swap')} | {j('prop')} | {j('oracle')} | {'/'.join(sorted({str(r['prop_path']) for r in rs}))} "
              f"| {acts} |")


if __name__ == "__main__":
    verdict_table()
    reruns()
    child_facts()
    run_stats()
    orphans()
    conformance()
    timing()
