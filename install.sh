#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 -c 'import sys; sys.exit("Install Python 3.12 or newer") if sys.version_info < (3, 12) else None'
if [ "${1:-}" = "--tray" ]; then
    python3 -m venv --system-site-packages .venv
else
    python3 -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt
echo "Installed. Run sh start.sh to start Bashpanel."
