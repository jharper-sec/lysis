"""PROTOTYPE: the oracle. Each mutant as plain source in a disposable copy, whole suite, plain pytest, no lysis
code in the process (a passive reporting plugin only), bytecode off. Copies keep the clone's path length so no
test id changes (EXE-4 finding of the macOS spike).
"""
import json
import os
import shutil
import signal
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, mutate

DETECTED = {"killed (assertion)", "killed (exception)", "killed (collection)", "unviable", "timeout"}
UNDETECTED = {"survived", "no coverage", "not activated"}
REPORTER = config.PROTO / "oracle_plugin"


def _copy_root(p, i):
    name = p["root"].name
    tag = f"o{i:02d}"
    return p["root"].parent / (tag + "x" * (len(name) - len(tag)))


def _env(copy, i):
    tmp = config.TMP_ROOT / f"o{i}"
    tmp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for k in ("PYTHONPYCACHEPREFIX",):
        env.pop(k, None)
    env.update(PYTHONPATH=f"{copy / 'src'}:{REPORTER}", PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0",
               TMPDIR=str(tmp) + "/")
    return env


def _pytest(p, copy, i, out, timeout):
    args = [str(p["python"]), "-B", "-m", "pytest"] + p["pytest_args"] + ["-q", "-p", "oracle_report"] + p["testpaths"]
    env = dict(_env(copy, i), ORACLE_OUT=str(out))
    if out.exists():
        out.unlink()
    t0 = time.perf_counter()
    proc = subprocess.Popen(args, cwd=copy, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    killed = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        killed = True
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.wait()
    wall = time.perf_counter() - t0
    data = json.loads(out.read_text()) if out.exists() and not killed else None
    return proc.returncode, killed, data, wall


def run(name, workers):
    p = config.project(name)
    res = p["results"]
    mutants = json.loads((res / "mutants.json").read_text())["run"]
    copies = []
    for i in range(workers):
        c = _copy_root(p, i)
        if c.exists():
            shutil.rmtree(c)
        shutil.copytree(p["root"], c, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        chk = subprocess.run([str(p["python"]), "-c", f"import {p['package']}; print({p['package']}.__file__)"],
                             cwd=c, env=_env(c, i), capture_output=True, text=True).stdout.strip()
        assert chk.startswith(str(c)), f"copy imports {chk}"
        copies.append(c)
    # baseline in each copy (twice in the first, to see oracle-side flakiness)
    bases = {}
    for i, c in enumerate(copies):
        rc, killed, data, wall = _pytest(p, c, i, config.TMP_ROOT / f"o{i}.json", 900)
        bases[i] = dict(data=data, wall=wall)
    # test ids can carry the copy's absolute path (werkzeug's test_path[...]): compare each copy with itself
    passed = {i: {t for t, o in b["data"]["outcomes"].items() if o == "passed"} for i, b in bases.items()}
    norm = lambda t, i: t.replace(str(copies[i]), "<root>")
    common_n = set.intersection(*({norm(t, i) for t in v} for i, v in passed.items()))
    flaky_oracle = sorted(set.union(*({norm(t, i) for t in v} for i, v in passed.items())) - common_n)
    id_diff = sorted(set(bases[0]["data"]["collected"]) ^ set(bases[1]["data"]["collected"]))[:6] if workers > 1 else []
    budget = 4 * max(b["wall"] for b in bases.values()) + 20
    print(f"oracle baselines: {len(common_n)} passing in every copy, {len(flaky_oracle)} differ, budget {budget:.0f}s;"
          f" ids differing between copies: {id_diff}", flush=True)

    free = list(range(workers))
    import threading
    lock = threading.Lock()
    results = {}

    def one(m):
        with lock:
            i = free.pop()
        c = copies[i]
        f = c / m["path"]
        orig = f.read_bytes()
        try:
            f.write_bytes(mutate.mutated_source(m, orig, probe=False))
            rc, killed, data, wall = _pytest(p, c, i, config.TMP_ROOT / f"o{i}.json", budget)
        finally:
            f.write_bytes(orig)
            with lock:
                free.append(i)
        if killed:
            v = "timeout"
        elif data is None:
            v = f"crashed (rc {rc})"
        else:
            failed = sorted(t for t, o in data["outcomes"].items() if o == "failed" and t in passed[i]
                            and norm(t, i) in common_n)
            coll_diff = set(bases[i]["data"]["collected"]) ^ set(data["collected"])
            if data["collect_errors"] or coll_diff:
                v = "killed (collection)"
            elif failed:
                v = "killed"
            else:
                v = "survived"
            m_res = dict(failed=failed[:5], n_failed=len(failed), collect_errors=data["collect_errors"][:3],
                         coll_diff=sorted(coll_diff)[:5])
        results[m["id"]] = dict(verdict=v, wall=round(wall, 2), **(m_res if data is not None and not killed else {}))

    t0 = time.perf_counter()
    with ThreadPoolExecutor(workers) as ex:
        for k, _ in enumerate(ex.map(one, mutants)):
            if k % 100 == 99:
                print(f"  oracle {k + 1}/{len(mutants)} {time.perf_counter() - t0:.0f}s", flush=True)
    (res / "oracle.json").write_text(json.dumps(dict(flaky=flaky_oracle, budget=budget, id_diff=id_diff,
                                                      baseline_walls=[b["wall"] for b in bases.values()],
                                                      wall=time.perf_counter() - t0, results=results), indent=1))
    for c in copies:
        shutil.rmtree(c)
    print(f"oracle: {Counter(r['verdict'] for r in results.values())} in {time.perf_counter() - t0:.0f}s")


def compare(name):
    p = config.project(name)
    res = p["results"]
    lys = {r["id"]: r for r in json.loads((res / "verdicts.json").read_text())}
    orc = json.loads((res / "oracle.json").read_text())["results"]
    rows, dis = Counter(), []
    for mid, o in orc.items():
        lv = lys[mid].get("verdict")
        ld = "detected" if lv in DETECTED else "undetected" if lv in UNDETECTED else lv
        od = "undetected" if o["verdict"] == "survived" else "detected" if o["verdict"] in (
            "killed", "killed (collection)", "timeout") else o["verdict"]
        rows[(ld, od)] += 1
        if ld != od:
            dis.append(dict(id=mid, lysis=lv, path=lys[mid].get("path"), oracle=o["verdict"], o=o,
                            kind=lys[mid]["mutant"]["kind"],
                            where=f"{lys[mid]['mutant']['path']}:{lys[mid]['mutant']['lineno']}",
                            change=f"{lys[mid]['mutant']['original'][:40]} -> {lys[mid]['mutant']['replacement'][:40]}",
                            plan=lys[mid]["plan"]["reason"]))
    out = dict(n=len(orc), agree=sum(v for (a, b), v in rows.items() if a == b),
               table={f"lysis {a} / oracle {b}": v for (a, b), v in sorted(rows.items(), key=str)},
               exact=Counter((lys[m].get("verdict"), orc[m]["verdict"]) for m in orc).most_common(),
               disagreements=dis)
    (res / "comparison.json").write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({k: out[k] for k in ("n", "agree", "table")}, indent=1))
    for d in dis[:40]:
        print(" ", d["id"], d["kind"], d["where"], d["change"], "|", d["lysis"], "vs", d["oracle"], "|", d["plan"][:60])
