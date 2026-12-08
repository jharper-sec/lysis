"""PROTOTYPE: INS conformance, inline guards vs code swapping, per mutant and per case.

    python run_conformance.py                 # driver: runs the three modes in subprocesses, compares
    python run_conformance.py --mode swap     # one mode, prints JSON

For every function-body mutant of confmod/confmatch: activate, run every case (value or exception type),
deactivate, run every case again. Swap mode also checks INS-1/INS-3 while the mutant is active.
"""
import argparse
import os
import importlib.util
import inspect
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))   # Linux spike: moved one level down
from lysis_spike.mutate import list_mutants, instrument  # noqa: E402
from lysis_spike.switch import SWITCH  # noqa: E402
from lysis_spike.swap import Swapper  # noqa: E402

MODULES = ["confmod", "confmatch"]


def run_cases(mod):
    out = {}
    for c in mod.CASES:
        try:
            out[c.__name__] = repr(c())
        except BaseException as e:  # noqa: BLE001
            out[c.__name__] = f"!{type(e).__name__}"
    return out


def load(name, mode):
    path = str(HERE / f"{name}.py")
    if mode == "guard":
        src = Path(path).read_text(encoding="utf-8")
        try:
            code, _ = instrument(src, name, path, SWITCH)
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        exec(code, mod.__dict__)
        return mod, None
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod, None


def snapshot(mod):
    fs = {k: v for k, v in vars(mod).items() if inspect.isfunction(v)}
    return {"dir": sorted(dir(mod)),
            "funcs": {k: (id(v), v.__name__, v.__qualname__, v.__module__, v.__doc__, str(inspect.signature(v)),
                          inspect.getsource(v)) for k, v in fs.items()}}


def one_mode(mode):
    import gc
    res = {"python": sys.version.split()[0], "mode": mode, "modules": {}}
    for name in MODULES:
        path = str(HERE / f"{name}.py")
        src = Path(path).read_text(encoding="utf-8")
        muts = [m for m in list_mutants(src, name) if m.region == "runtime"]
        mod, err = load(name, mode)
        r = {"error": err, "mutants": {}}
        res["modules"][name] = r
        if mod is None:
            continue
        r["baseline"] = run_cases(mod)
        sw = None
        if mode == "swap":
            sw = Swapper(SWITCH, [path])
            gc.collect()
            r["index"] = sw.build_index()
            gc.freeze()
            snap0 = snapshot(mod)
        for m in muts:
            if hasattr(mod, "LAZY"):
                mod.LAZY.clear()        # lazily built state is rebuilt under every mutant
            SWITCH.hits.clear()
            rec = {"scope": m.scope, "op": m.op, "line": m.line, "before": m.before, "after": m.after}
            if mode == "guard":
                SWITCH.id = m.id
                rec["active"] = run_cases(mod)
                SWITCH.id = ""
            elif mode == "swap":
                prep = sw.prepare(m.id, name, path)
                info = sw.activate(prep)
                rec["active"] = run_cases(mod)
                s1 = snapshot(mod)
                rec["ins_ok"] = s1 == snap0
                if not rec["ins_ok"]:
                    rec["ins_diff"] = [k for k in s1["funcs"] if s1["funcs"][k] != snap0["funcs"].get(k)] + \
                                      (["dir"] if s1["dir"] != snap0["dir"] else [])
                rv = sw.revert()
                rec["swap"] = {k: info.get(k) for k in ("reach", "shape", "direct", "via", "stale_live",
                                                        "swap_errors", "pre_existing_gens", "freevars_change",
                                                        "reason")}
                rec["revert"] = rv
            else:
                rec["active"] = None
            rec["hits"] = SWITCH.hits.get(m.id, 0)
            rec["post"] = run_cases(mod)
            r["mutants"][m.id] = rec
    return res


def driver():
    # Linux spike: 3.10 (no co_qualname) and 3.15 added; 3.14 is the official image's (distro-like) build
    vers = ["3.10", "3.11", "3.12", "3.13", "3.14", "3.15"]
    report = {}
    for v in vers:
        per = {}
        for mode in ("plain", "guard", "swap"):
            # macOS spike: 3.14 is Homebrew's framework build; the others are uv's python-build-standalone (aarch64)
            w = os.environ.get("LYSIS_WORK", "")
            exe = "/opt/homebrew/bin/python3.14" if v == "3.14" else f"{w}/uvpy/cpython-{v}-macos-aarch64-none/bin/python{v}"
            out = subprocess.run([exe, "-B", __file__, "--mode", mode],
                                 capture_output=True, text=True, encoding="utf-8")
            if out.returncode:
                print(f"[{v} {mode}] FAILED\n{out.stderr[-3000:]}")
                break
            per[mode] = json.loads(out.stdout)
        if len(per) < 3:
            continue
        report[v] = compare(per)
    (HERE / "results-macos.json").write_text(json.dumps(report, indent=1, sort_keys=True), encoding="utf-8")
    for v, rep in report.items():
        print(f"\n=== CPython {rep['python']}")
        print(json.dumps(rep["summary"], indent=1))


def compare(per):
    plain, guard, swap = per["plain"], per["guard"], per["swap"]
    rows = []
    summ = {"mutants": 0, "guard_uninstrumentable_modules": [], "active_differs": 0, "post_differs_guard": 0,
            "post_differs_swap": 0, "hits_guard_zero": 0, "hits_swap_zero": 0, "ins_violations": 0, "reach": {},
            "swap_errors": 0, "stale_live": 0, "born_closures_reverted": 0, "pre_existing_gens": 0}
    for name, sm in swap["modules"].items():
        gm = guard["modules"][name]
        base = plain["modules"][name]["baseline"]
        if gm["error"]:
            summ["guard_uninstrumentable_modules"].append(f"{name}: {gm['error'][:100]}")
        for mid, s in sm["mutants"].items():
            g = gm["mutants"].get(mid)
            summ["mutants"] += 1
            summ["reach"][s["swap"]["reach"]] = summ["reach"].get(s["swap"]["reach"], 0) + 1
            row = {"module": name, "id": mid, "scope": s["scope"], "line": s["line"],
                   "mut": f"{s['before']} -> {s['after']}", "shape": s["swap"]["shape"], "reach": s["swap"]["reach"],
                   "hits_swap": s["hits"], "hits_guard": g["hits"] if g else None}
            if g:
                diff = {c: (g["active"][c], s["active"][c]) for c in s["active"] if g["active"][c] != s["active"][c]}
                if diff:
                    summ["active_differs"] += 1
                    row["active_diff"] = diff
                if g["post"] != base:
                    summ["post_differs_guard"] += 1
                    row["post_diff_guard"] = {c: g["post"][c] for c in base if g["post"][c] != base[c]}
                if g["hits"] == 0:
                    summ["hits_guard_zero"] += 1
            if s["post"] != base:
                summ["post_differs_swap"] += 1
                row["post_diff_swap"] = {c: s["post"][c] for c in base if s["post"][c] != base[c]}
            if s["hits"] == 0:
                summ["hits_swap_zero"] += 1
            if not s.get("ins_ok", True):
                summ["ins_violations"] += 1
                row["ins_diff"] = s.get("ins_diff")
            summ["swap_errors"] += len(s["swap"]["swap_errors"] or [])
            summ["stale_live"] += s["swap"]["stale_live"] or 0
            summ["born_closures_reverted"] += s["revert"].get("born_closures_reverted", 0)
            summ["pre_existing_gens"] += s["swap"]["pre_existing_gens"] or 0
            rows.append(row)
    return {"python": swap["python"], "summary": summ, "rows": rows}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode")
    a = ap.parse_args()
    if a.mode:
        print(json.dumps(one_mode(a.mode)))
    else:
        driver()
