"""PROTOTYPE (throwaway): run NSESS whole-suite sessions in one RWorker; LEAK=1 traces purged-but-alive modules to kept roots.

  LEAK=1 NSESS=3 <venv>/python -B leakdiag.py <project> <variant> [pytest paths...]
"""
import os, sys, json
sys.path.insert(0, os.getcwd())
os.environ["LYSIS_LEAK"] = os.environ.get("LEAK", "")
import run_reimport as rr
ctx = rr.Ctx(sys.argv[1], 1)
w = rr.RWorker(ctx, 50, sys.argv[2])
col = sys.argv[3:] + ctx.p["opts"]
for i in range(int(os.environ.get("NSESS", "3"))):
    r = w.run(f"leak{i}", col, budget=900)
    print(i, r["status"], "tests", len(r.get("results", [])), "fails", sum(1 for x in r.get("results", []) if not x["ok"]),
          "purged", r.get("purged"), "alive", r.get("purged_alive_n"), "mem", r.get("mem"))
    for p in r.get("leak_paths", [])[:6]:
        print("   ", p["module"], " <- ".join(p["chain"]))
w.close()
