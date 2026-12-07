#!/bin/sh
# PROTOTYPE: clones + venvs for the Linux spike, in the container's /work volume (runs as runner).
# Same project versions as the subprocess spike; CPython 3.14 (official image), pytest 9.2.0.
set -eux
mkdir -p /work/clones && cd /work/clones
[ -d werkzeug ] || { git clone -q https://github.com/pallets/werkzeug && git -C werkzeug checkout -q 3.1.9; }
[ -d cloudpickle ] || { git clone -q https://github.com/cloudpipe/cloudpickle && git -C cloudpickle checkout -q b92b61d; }
[ -d pebble ] || { git clone -q https://github.com/noxdafox/pebble && git -C pebble checkout -q f274c00; }
python3.14 -m venv /work/venv-werkzeug
/work/venv-werkzeug/bin/pip -q install pytest==9.2.0 -e /work/clones/werkzeug cffi cryptography ephemeral-port-reserve pytest-timeout watchdog 2>&1 | tail -2
python3.14 -m venv /work/venv-cloudpickle
cp -r /work/clones/cloudpickle/tests/cloudpickle_testpkg /work/cloudpickle_testpkg_copy
/work/venv-cloudpickle/bin/pip -q install pytest==9.2.0 -e /work/clones/cloudpickle /work/cloudpickle_testpkg_copy psutil numpy 2>&1 | tail -2
python3.14 -m venv /work/venv-pebble
/work/venv-pebble/bin/pip -q install pytest==9.2.0 2>&1 | tail -2
for p in werkzeug cloudpickle pebble; do git -C /work/clones/$p status --short | head; done
