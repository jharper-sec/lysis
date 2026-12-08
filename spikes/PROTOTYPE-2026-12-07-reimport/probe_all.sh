#!/bin/bash
# PROTOTYPE helper: eligibility probe on every project (warm cache, two fresh null runs, k re-import null sessions)
T=/c/Users/jonny/AppData/Local/Temp/claude/s
declare -A PY=( [drf]=$T/684692927917/scratchpad/venv-drf [dot]=$T/844112927846/scratchpad/venv-dot [conn]=$T/844112927846/scratchpad/venv-conn
  [werkzeug]=$T/851856386684/scratchpad/venv-werkzeug [cloudpickle]=$T/851856386684/scratchpad/venv-cloudpickle
  [pebble]=$T/851856386684/scratchpad/venv-pebble [star]=$T/684692927917/scratchpad/venv-star )
for p in "$@"; do
  ${PY[$p]}/Scripts/python.exe -B run_reimport.py --project $p --phase ${PHASES:-warm,null,rnull} --variants ${VARIANTS:-R13,Rall} --k 3 > logs/$p-${TAG:-probe}.log 2>&1 &
done
wait
