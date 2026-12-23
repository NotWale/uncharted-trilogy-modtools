#!/usr/bin/env bash
# Starts the Uncharted Trilogy ucmod Tool. The first start puts what it needs (Qt, numpy, Pillow: about 300 MB) into its
# own folder, ~/.local/share/uncharted-modtool; nothing else on the system changes. Delete that folder to undo it.
# When the distribution's own packages are there (Arch: pyside6 python-numpy python-pillow), they are used instead.
set -euo pipefail
here=$(dirname -- "$(readlink -f -- "$0")")
log=${XDG_CACHE_HOME:-$HOME/.cache}/uncharted-modtool/app.log
env=${XDG_DATA_HOME:-$HOME/.local/share}/uncharted-modtool/python
need='import PySide6.QtOpenGLWidgets, PySide6.QtSvg, numpy, PIL'
say() { echo "$1"; [[ -t 1 ]] || { command -v notify-send >/dev/null && notify-send 'Uncharted Trilogy ucmod Tool' "$1"; } || true; }
mkdir -p "$(dirname -- "$log")"
if python3 -c "$need" 2>/dev/null; then
    python=python3
else
    python=$env/bin/python
    if ! "$python" -c "$need" 2>/dev/null; then
        say 'First start: downloading Qt, numpy and Pillow (a minute or two) ...'
        rm -rf -- "$env"
        if ! { python3 -m venv "$env" && "$python" -m pip install --quiet --disable-pip-version-check PySide6-Essentials numpy pillow; }; then
            rm -rf -- "$env"
            say 'That did not work (internet?). On Arch this does the same: sudo pacman -S pyside6 python-numpy python-pillow'
            exit 1
        fi
        say 'Ready.'
    fi
fi
# Without a running Wayland session Qt would first try it and complain.
if [[ -n ${DISPLAY:-} && ! -S ${XDG_RUNTIME_DIR:-/nonexistent}/${WAYLAND_DISPLAY:-wayland-0} && ${WAYLAND_DISPLAY:-} != /* ]]; then
    export QT_QPA_PLATFORM=xcb
fi
cd -- "$here"
if [[ -t 1 ]]; then exec "$python" modtool.py "$@"; fi
if ! "$python" modtool.py "$@" > "$log" 2>&1; then say "The app stopped with an error: $log"; exit 1; fi
