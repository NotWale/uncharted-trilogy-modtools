#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Starts the app (modtool.sh sets up what it needs first; in the AppImage and the .exe everything is there)."""
import os
import sys

BUNDLE = os.environ.get('UCMODTOOL_BUNDLE')


def missing_libraries():
    """Linux: Qt needs a few small X11 libraries that not every distribution installs. The AppImage brings them, and uses
    its own only where the system has none."""
    import ctypes
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x11')
    waiting = sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def system_has(name):
        try:
            ctypes.CDLL(name)
            return True
        except OSError:
            return False
    # The two halves of xkbcommon know each other's insides: both from the system, or both from here.
    pair = [n for n in waiting if n.startswith('libxkbcommon')]
    waiting = [n for n in waiting if n not in pair and not system_has(n)]
    if pair and not system_has('libxkbcommon-x11.so.0'):
        waiting = pair + waiting
    for _ in range(4):                 # (some need each other: again until all are in)
        left = []
        for name in waiting:
            try:
                ctypes.CDLL(os.path.join(folder, name), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                left.append(name)
        waiting = left


def write_log():
    """Without a terminal, what would be printed goes to app.log in the cache folder. (Nothing else of the app is loaded
    here: what goes wrong while it loads has to be in the log.)"""
    if sys.stderr and sys.stderr.isatty():
        return None
    if os.name == 'nt':
        folder = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'uncharted-modtool', 'cache')
    else:
        folder = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'uncharted-modtool')
    try:
        os.makedirs(folder, exist_ok=True)
        log = open(os.path.join(folder, 'app.log'), 'w', encoding='utf-8', errors='replace', buffering=1)
    except OSError:
        return None
    if os.name != 'nt':
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log
    return log.name


def tell(text):
    """A message where there is no app to show it."""
    print(text, file=sys.stderr)
    if os.name == 'nt':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, 'Uncharted Trilogy ucmod Tool', 0x10)
    elif BUNDLE:
        import shutil
        import subprocess
        for command in (['kdialog', '--error', text], ['zenity', '--error', '--no-markup', '--text', text],
                        ['notify-send', 'Uncharted Trilogy ucmod Tool', text]):
            if shutil.which(command[0]):
                subprocess.run(command, check=False)
                break


def start():
    log = write_log() if BUNDLE else None
    if BUNDLE and sys.platform.startswith('linux'):
        missing_libraries()
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
        import PySide6.QtOpenGLWidgets  # noqa: F401
    except ImportError as e:
        if not BUNDLE:
            sys.exit(f'{e}\nThe app needs PySide6, numpy and Pillow: start it with modtool.sh, or '
                     'pip install PySide6-Essentials numpy pillow')
        old = 'Windows 10 version 1903 or newer' if os.name == 'nt' else 'a Linux desktop from about 2022 or newer (glibc 2.34) with a graphics driver'
        tell(f'The app cannot start on this system: {e}\n\nIt needs {old}.')
        return 1
    try:
        from gui.app import main
        return main()
    except Exception as e:             # noqa: BLE001 (the last chance to say anything)
        import traceback
        traceback.print_exc()
        tell(f'The app stopped with an error: {type(e).__name__}: {e}' + (f'\n\nDetails: {log}' if log else ''))
        return 1


if __name__ == '__main__':
    sys.exit(start())
