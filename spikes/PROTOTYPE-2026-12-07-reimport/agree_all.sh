#!/bin/bash
# PROTOTYPE helper: agree + analyze per project (batch 1: dot star werkzeug; pebble nullx alongside), then batch 2.
T=/c/Users/jonny/AppData/Local/Temp/claude/s
declare -A PY=( [drf]=$T/684692927917/scratchpad/venv-drf [dot]=$T/844112927846/scratchpad/venv-dot
  [werkzeug]=$T/851856386684/scratchpad/venv-werkzeug [cloudpickle]=$T/851856386684/scratchpad/venv-cloudpickle
  [pebble]=$T/851856386684/scratchpad/venv-pebble [star]=$T/684692927917/scratchpad/venv-star )
run() { ${PY[$1]}/Scripts/python.exe -B run_reimport.py --project $1 "${@:2}"; }
for p in dot star werkzeug; do run $p --phase agree,analyze --variants Fc,R13,R13c,Rsite --pool 4 > logs/$p-agree.log 2>&1 & done
run pebble --phase nullx --k 3 > logs/pebble-nullx.log 2>&1 &
wait
for p in cloudpickle pebble; do run $p --phase agree,analyze --variants Fc,R13,R13c,Rsite --pool 4 > logs/$p-agree.log 2>&1 & done
wait
