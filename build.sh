#!/usr/bin/env bash
# Makes the AppImage (Linux) and the .exe (Windows) in dist/. See build/build.py.
exec python3 "$(dirname -- "$(readlink -f -- "$0")")/build/build.py" "$@"
