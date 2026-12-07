#!/bin/sh
# PROTOTYPE: run a harness command in the container from a private copy of the spike (/work/fs/spike-<n>: the bind
# mount is slow for imports, and a copy per invocation keeps a running phase on the code it started with); results
# go straight to the bind mount (LYSIS_RESULTS=/src/results).
#   docker exec -u runner lysis-fork sh /src/docker/run.sh /work/fs/venv-mit/bin/python -B run_fork.py --project mit --phase map
set -e
D=/work/fs/spike-$(date +%s%N)
mkdir -p $D /work/fs/scratch /src/results
(cd /src && tar cf - --exclude=./results --exclude=./logs --exclude='__pycache__' .) | (cd $D && tar xf -)
cd $D
export LYSIS_RESULTS=/src/results
exec "$@"
