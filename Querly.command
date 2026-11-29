#!/bin/bash
# Double-click to start Querly Live on a Mac. It updates itself first.
cd "$(dirname "$0")" || exit 1
exec python3 launcher.py "$@"
