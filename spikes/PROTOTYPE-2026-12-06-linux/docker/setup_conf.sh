#!/bin/sh
# PROTOTYPE: venv for the conformance suite, and the child bootstrap (.pth) in every test venv.
set -eux
[ -x /work/venv-conf/bin/python ] || python3.14 -m venv /work/venv-conf
/work/venv-conf/bin/pip -q install pytest==9.2.0
for v in conf werkzeug cloudpickle pebble; do python3.14 /work/spike/site/install_boot.py /work/venv-$v/bin/python; done
