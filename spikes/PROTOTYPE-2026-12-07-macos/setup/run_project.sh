#!/bin/sh
# PROTOTYPE: every phase for one real project, in order (tree-hash failures do not stop the chain; they are logged).
P=$1; POOL=${2:-3}
PY="$LYSIS_WORK/venv-tools/bin/python -B run_macos.py --project $P"
$PY --phase map,baseline,sample
$PY --phase audited --variant prop --pool $POOL
$PY --phase audited --variant prop-win --pool $POOL
$PY --phase oracle,analyze
$PY --phase floor
