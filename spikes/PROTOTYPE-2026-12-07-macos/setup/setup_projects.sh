#!/bin/sh
# PROTOTYPE: clones + venvs for the macOS spike (same pins as the Linux spike), under $LYSIS_WORK.
# Homebrew CPython 3.14 (framework build), pytest 9.2.0; uv-managed CPython 3.10-3.15 for the INS-6 matrix.
set -eux
W=${LYSIS_WORK:?set LYSIS_WORK}
PY=${LYSIS_PY:-/opt/homebrew/bin/python3.14}
mkdir -p "$W/clones" && cd "$W/clones"
[ -d werkzeug ] || { git clone -q https://github.com/pallets/werkzeug && git -C werkzeug checkout -q 3.1.9; }
[ -d cloudpickle ] || { git clone -q https://github.com/cloudpipe/cloudpickle && git -C cloudpickle checkout -q b92b61d; }
[ -x "$W/venv-tools/bin/python" ] || $PY -m venv "$W/venv-tools"
"$W/venv-tools/bin/pip" -q install uv psutil
[ -x "$W/venv-werkzeug/bin/python" ] || $PY -m venv "$W/venv-werkzeug"
"$W/venv-werkzeug/bin/pip" -q install pytest==9.2.0 -e "$W/clones/werkzeug" cffi cryptography ephemeral-port-reserve pytest-timeout watchdog 2>&1 | tail -2
[ -x "$W/venv-cloudpickle/bin/python" ] || $PY -m venv "$W/venv-cloudpickle"
rm -rf "$W/cloudpickle_testpkg_copy"; cp -r "$W/clones/cloudpickle/tests/cloudpickle_testpkg" "$W/cloudpickle_testpkg_copy"
"$W/venv-cloudpickle/bin/pip" -q install pytest==9.2.0 -e "$W/clones/cloudpickle" "$W/cloudpickle_testpkg_copy" psutil numpy 2>&1 | tail -2
[ -x "$W/venv-conf/bin/python" ] || $PY -m venv "$W/venv-conf"
"$W/venv-conf/bin/pip" -q install pytest==9.2.0
UV_PYTHON_INSTALL_DIR="$W/uvpy" "$W/venv-tools/bin/uv" python install 3.10 3.11 3.12 3.13 3.15
for p in werkzeug cloudpickle; do git -C "$W/clones/$p" status --short | head; done
