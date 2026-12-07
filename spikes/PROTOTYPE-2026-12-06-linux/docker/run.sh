#!/bin/sh
# PROTOTYPE: run a harness command in the container, from a copy of the spike in /work/spike (the bind mount is
# slow for imports); results go straight to the bind mount (LYSIS_RESULTS=/src/results).
#   docker exec -u runner lysis-linux sh /src/docker/run.sh python3.14 -B run_linux.py --project conf --phase map
set -e
mkdir -p /work/spike /work/scratch /src/results
(cd /src && tar cf - --exclude=./results --exclude='__pycache__' .) | (cd /work/spike && tar xf -)
cd /work/spike
export LYSIS_RESULTS=/src/results
exec "$@"
