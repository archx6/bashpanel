#!/bin/bash
set -eu
if [ "$1" = start ]; then
    setsid "$DUMMY_PY" "$(dirname "$0")/service.py" "$2" "$3" >"$3.out" 2>"$3.err" &
    echo "$!" >"$3.main"
else
    kill "$(cat "$3.main")"
    echo "Stop script ran"
fi
