#!/bin/sh
# PROTOTYPE: clones + venvs for the fork-snapshot spike in the container's /work volume (runs as runner).
# Same pins as the import-time spike; CPython 3.13 (uv / python-build-standalone) like its 3.13.1 on Windows.
# The projects are not installed (the worker puts <project>/<src> first on sys.path), except dateutil (editable,
# for its package metadata).
set -eux
B=/work/fs
mkdir -p $B/clones && cd $B/clones
clone() { [ -d $1 ] || git clone -q --depth 1 --branch $3 $2 $1; git -C $1 log -1 --format="$1 %h %d"; }
clone werkzeug https://github.com/pallets/werkzeug 3.1.9
clone dateutil https://github.com/dateutil/dateutil 4.0.0
clone pint https://github.com/hgrecco/pint 0.26.2
clone mit https://github.com/more-itertools/more-itertools v11.2.1
PY=$(uv python find 3.13)
for p in werkzeug dateutil pint mit; do
  [ -x $B/venv-$p/bin/python ] || uv venv -q -p "$PY" $B/venv-$p
  uv pip install -q -p $B/venv-$p/bin/python pytest==9.2.0
  uv pip uninstall -q -p $B/venv-$p/bin/python $p 2>/dev/null || true
done
uv pip install -q -p $B/venv-werkzeug/bin/python cffi cryptography ephemeral-port-reserve pytest-timeout watchdog markupsafe
uv pip install -q -p $B/venv-dateutil/bin/python pytest-cov freezegun hypothesis attrs six -e $B/clones/dateutil
uv pip install -q -p $B/venv-pint/bin/python pytest-subtests platformdirs typing_extensions flexcache flexparser
for p in werkzeug dateutil pint mit; do
  git -C $B/clones/$p status --short | head
  echo "== $p: $(uv pip list -p $B/venv-$p/bin/python 2>/dev/null | tail -n +3 | awk '{print $1"="$2}' | tr '\n' ' ')"
done
