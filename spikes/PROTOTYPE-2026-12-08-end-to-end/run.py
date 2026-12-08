"""PROTOTYPE: lysis end-to-end spike CLI.

    python run.py run werkzeug [--sample 150 60] [--warm 4] [--fresh 4]
    python run.py oracle werkzeug [--workers 8]
    python run.py compare werkzeug
    python run.py explain werkzeug <mutant-id>
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "oracle", "compare", "explain"])
    ap.add_argument("project")
    ap.add_argument("mid", nargs="?")
    ap.add_argument("--sample", nargs=2, type=int)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--warm", type=int, default=4)
    ap.add_argument("--fresh", type=int, default=4)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rules", choices=["v15", "v16"], default="v15")
    a = ap.parse_args()
    from lysis_proto import config
    if a.cmd == "run":
        from lysis_proto.supervisor import Pipeline
        Pipeline(a.project, sample=a.sample, seed=a.seed, warm_workers=a.warm, fresh_workers=a.fresh,
                 rules=a.rules).run()
    elif a.cmd == "oracle":
        from lysis_proto import oracle
        oracle.run(a.project, a.workers)
    elif a.cmd == "compare":
        from lysis_proto import oracle
        oracle.compare(a.project)
    elif a.cmd == "explain":
        from lysis_proto import report
        report.explain(config.project(a.project)["results"], a.mid)


if __name__ == "__main__":
    main()
