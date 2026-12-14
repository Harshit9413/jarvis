#!/usr/bin/env bash
# Start Jarvis hands-free. Usage: ./run.sh [chat|hear|voices|...]  (default: listen)
cd "$(dirname "$(readlink -f "$0")")" && exec .venv/bin/python -u main.py "${@:-listen}"
