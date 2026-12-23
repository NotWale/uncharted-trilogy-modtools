#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Makes the versions for sharing, both on Linux, without a Windows PC:

    ./build.sh                 both
    ./build.sh appimage        dist/Uncharted_ucmod_Tool-<version>-x86_64.AppImage
    ./build.sh windows         dist/Uncharted_ucmod_Tool-<version>.exe
    ./build.sh --clean         forgets the downloads first

Each holds its own Python, Qt, numpy and Pillow: nobody has to install anything. The version is in build/version.txt.
Downloads (about 400 MB, once) and everything unpacked go to build/work, which can be deleted at any time.
Needs Python 3.9 or newer with pip and venv, and internet access. (On Windows `python build\\build.py windows` works too.)
"""
import argparse
import gzip
import hashlib
import io
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORK, DIST = os.path.join(HERE, 'work'), os.path.join(ROOT, 'dist')
NAME = 'Uncharted_ucmod_Tool'
TITLE = 'Uncharted Trilogy ucmod Tool'

# Everything that is downloaded, in fixed versions: the same build tomorrow.
PYTHON, PYTHON_DATE = '3.13.18', '20261215'
PYTHON_URL = ('https://github.com/astral-sh/python-build-standalone/releases/download/{date}/cpython-{version}%2B{date}-'
              '{system}-install_only_stripped.tar.gz')
PYTHON_SHA256 = {'linux': 'ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7',
                 'windows': '8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932'}
PACKAGES = ['PySide6-Essentials==6.12.1', 'numpy==2.5.5', 'pillow==13.0.0']
PLATFORMS = {'linux': ('x86_64-unknown-linux-gnu', ['manylinux_2_34_x86_64', 'manylinux_2_28_x86_64', 'manylinux_2_27_x86_64',
                                                   'manylinux_2_17_x86_64', 'manylinux2014_x86_64']),
             'windows': ('x86_64-pc-windows-msvc', ['win_amd64'])}
APPIMAGETOOL = 'https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage'
RUNTIME = 'https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64'
# Small X11 and OpenGL loader libraries Qt needs and not every distribution installs, from Ubuntu 20.04 (so they run on
# older systems too). The app uses them only where the system has none; the graphics driver is always the system's.
UBUNTU, SERIES = 'http://archive.ubuntu.com/ubuntu', 'focal'
X11 = ['libxcb-cursor0', 'libxcb-icccm4', 'libxcb-image0', 'libxcb-keysyms1', 'libxcb-render-util0', 'libxcb-util1',
       'libxcb-xinerama0', 'libxcb-xkb1', 'libxkbcommon0', 'libxkbcommon-x11-0', 'libglvnd0', 'libegl1', 'libopengl0']

APP_FILES = ['modtool.py', 'ucmt.py', 'README.md', 'FORMAT.md', 'gui', 'blender']
# The parts of Qt the app uses. Everything else in PySide6 (QML, designer, PDF, ...) stays out: a third of the size.
QT_MODULES = {'QtCore', 'QtGui', 'QtWidgets', 'QtOpenGL', 'QtOpenGLWidgets', 'QtSvg', 'QtDBus'}
QT_LIBRARIES = {'Core', 'Gui', 'Widgets', 'OpenGL', 'OpenGLWidgets', 'Svg', 'DBus', 'XcbQpa', 'WaylandClient',
                'WaylandEglClientHwIntegration', 'WlShellIntegration', 'EglFSDeviceIntegration'}
QT_PLUGINS = {'platforms', 'platformthemes', 'imageformats', 'iconengines', 'styles', 'xcbglintegrations', 'egldeviceintegrations',
              'platforminputcontexts', 'wayland-decoration-client', 'wayland-graphics-integration-client',
              'wayland-shell-integration', 'generic'}


def say(text):
    print(f'\n== {text}', flush=True)


def fetch(url, name=None, sha256=None):
    """A download, kept in work/downloads."""
    path = os.path.join(WORK, 'downloads', name or url.rsplit('/', 1)[-1].replace('%2B', '+'))
    if not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        print(f'  {url}', flush=True)
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(path + '.part', 'wb') as f:
                shutil.copyfileobj(r, f)
        except OSError as e:
            sys.exit(f'\nDownload failed: {url}\n{e}')
        os.replace(path + '.part', path)
    if sha256:
        with open(path, 'rb') as f:
            if hashlib.sha256(f.read()).hexdigest() != sha256:
                os.remove(path)
                sys.exit(f'{path}: wrong checksum, removed. Run the build again.')
    return path


def run(*command, **more):
    r = subprocess.run([str(c) for c in command], **more)
    if r.returncode:
        sys.exit(f'\nThis step failed ({r.returncode}): {" ".join(str(c) for c in command[:6])} ...')
    return r


def fresh(*parts):
    path = os.path.join(WORK, *parts)
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path)
    return path


def tools():
    """A Python of the build's own with pip and the C compiler (zig), so nothing has to be installed on this computer."""
    folder = os.path.join(WORK, 'tools')
    python = os.path.join(folder, 'Scripts' if os.name == 'nt' else 'bin', 'python')
    if subprocess.run([python, '-c', 'import ziglang, PIL, PySide6'], capture_output=True).returncode if \
            os.path.exists(python) or os.path.exists(python + '.exe') else True:
        say('Preparing the build tools')
        if os.path.isdir(folder):
            shutil.rmtree(folder)
        run(sys.executable, '-m', 'venv', folder)
        run(python, '-m', 'pip', 'install', '-q', '--disable-pip-version-check', 'ziglang==0.17.1', 'pillow', PACKAGES[0])
    return python


def unpack_python(system, folder):
    path = fetch(PYTHON_URL.format(version=PYTHON, date=PYTHON_DATE, system=PLATFORMS[system][0]), sha256=PYTHON_SHA256[system])
    with tarfile.open(path) as t:
        # (python/share holds terminal descriptions and manuals: not needed, and its links confuse some versions of tarfile)
        members = [m for m in t.getmembers() if not m.name.startswith('python/share/')]
        t.extractall(folder, members, **({'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}))


def python_with_packages(system, python):
    """work/<system>/python: a complete Python for that system with Qt, numpy and Pillow, cut down to what is used."""
    tags = PLATFORMS[system][1]
    say(f'Python {PYTHON} and packages for {system}')
    folder = fresh(system)
    unpack_python(system, folder)
    home = os.path.join(folder, 'python')
    short = '.'.join(PYTHON.split('.')[:2])
    lib = os.path.join(home, 'Lib') if system == 'windows' else os.path.join(home, 'lib', 'python' + short)
    site = os.path.join(lib, 'site-packages')
    wheels = os.path.join(WORK, 'downloads', f'wheels-{system}')
    run(python, '-m', 'pip', 'download', '-q', '--disable-pip-version-check', '--only-binary', ':all:', '--python-version', short,
        '--implementation', 'cp', '--abi', 'cp' + short.replace('.', ''), '--abi', 'abi3', '--abi', 'none',
        *[x for t in tags for x in ('--platform', t)], '-d', wheels, *PACKAGES)
    newest = {}
    for w in sorted(os.listdir(wheels), key=lambda w: os.path.getmtime(os.path.join(wheels, w))):
        newest[w.split('-')[0].lower()] = w
    for w in newest.values():
        print('  ' + w)
        with zipfile.ZipFile(os.path.join(wheels, w)) as z:
            z.extractall(site)

    # -- what is not needed
    for name in ('ensurepip', 'idlelib', 'lib2to3', 'tkinter', 'turtledemo', 'pydoc_data', 'test', 'unittest', 'venv',
                 'site-packages/pip', 'site-packages/numpy/tests', 'site-packages/numpy/f2py', 'site-packages/numpy/testing'):
        if name != 'site-packages/numpy/testing':           # (numpy imports it lazily: stays)
            shutil.rmtree(os.path.join(lib, *name.split('/')), ignore_errors=True)
    for name in ('share', 'include', 'Tools', 'tcl', 'libs', 'Scripts', 'lib/itcl4*', 'lib/tcl*', 'lib/tk*', 'lib/thread*', 'lib/pkgconfig'):
        import glob
        for p in glob.glob(os.path.join(home, *name.split('/'))):
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
    side = os.path.join(site, 'PySide6')
    for entry in os.listdir(side):
        p = os.path.join(side, entry)
        module = re.fullmatch(r'(Qt\w+?)(\.abi3)?\.(so|pyd|pyi)', entry)
        library = re.fullmatch(r'Qt6(\w+)\.dll', entry)
        if module and (module[1] not in QT_MODULES or entry.endswith('.pyi')) or library and library[1] not in QT_LIBRARIES or \
                entry.endswith(('.exe', '.pyi', '.lib')) or entry in (
                    'qml', 'translations', 'resources', 'metatypes', 'typesystems', 'glue', 'include', 'scripts', 'doc', 'support',
                    'lupdate', 'lrelease', 'uic', 'rcc', 'designer', 'linguist', 'assistant', 'qmlls', 'qmllint', 'qmlformat',
                    'balsam', 'balsamui', 'qsb', 'svgtoqml') or re.match(r'(avcodec|avformat|avutil|swresample|swscale|opengl32sw)', entry):
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    qt = os.path.join(side, 'Qt') if system == 'linux' else side
    for entry in os.listdir(qt) if system == 'linux' else []:
        if entry not in ('lib', 'plugins'):
            shutil.rmtree(os.path.join(qt, entry)) if os.path.isdir(os.path.join(qt, entry)) else os.remove(os.path.join(qt, entry))
    for entry in os.listdir(os.path.join(qt, 'plugins')):
        if entry not in QT_PLUGINS:
            shutil.rmtree(os.path.join(qt, 'plugins', entry))
    if system == 'linux':
        for entry in os.listdir(os.path.join(qt, 'lib')):
            m = re.match(r'libQt6(\w+)\.so', entry)
            if m and m[1] not in QT_LIBRARIES or os.path.isdir(os.path.join(qt, 'lib', entry)):
                p = os.path.join(qt, 'lib', entry)
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        drop_unloadable(qt)
    return folder, home


def needed(path):
    """The libraries an ELF file asks for."""
    with open(path, 'rb') as f:
        b = f.read()
    if b[:4] != b'\x7fELF':
        return []
    at, size, n = struct.unpack_from('<Q', b, 40)[0], *struct.unpack_from('<HH', b, 58)
    sections = [struct.unpack_from('<IIQQQQIIQQ', b, at + i * size) for i in range(n)]
    for s in sections:
        if s[1] == 6:                                      # .dynamic
            names = sections[s[6]]
            out = []
            for o in range(s[4], s[4] + s[5], 16):
                tag, value = struct.unpack_from('<qQ', b, o)
                if tag == 1:
                    start = names[4] + value
                    out.append(b[start:b.index(b'\0', start)].decode())
            return out
    return []


def drop_unloadable(qt):
    """Plugins that ask for a part of Qt that was left out would only fail to load."""
    have = set(os.listdir(os.path.join(qt, 'lib')))
    for folder, _, files in os.walk(os.path.join(qt, 'plugins')):
        for f in files:
            p = os.path.join(folder, f)
            lost = [n for n in needed(p) if n.startswith('libQt6') and n not in have]
            if lost:
                os.remove(p)


def put_app(folder, python, home):
    """The app's own files, and everything compiled ahead (a package cannot store that later)."""
    app = os.path.join(folder, 'app')
    os.makedirs(app)
    for name in APP_FILES:
        source = os.path.join(ROOT, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(app, name), ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.*'))
        elif os.path.isfile(source):
            shutil.copy(source, app)
        elif name != 'FORMAT.md':
            sys.exit(f'{source} is missing.')
    with open(os.path.join(app, 'version.txt'), 'w', encoding='utf-8') as f:
        f.write(version() + '\n')
    return app


def compile_all(python, *folders):
    run(python, '-m', 'compileall', '-q', '-j', '0', '--invalidation-mode', 'unchecked-hash', *folders,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def version():
    with open(os.path.join(HERE, 'version.txt'), encoding='utf-8') as f:
        return f.read().strip()


def qt_env(python):
    """For running Qt during the build: also on a computer without a desktop, which lacks some libraries."""
    env = {**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}
    if sys.platform.startswith('linux') and subprocess.run([python, '-c', 'import PySide6.QtSvg'], capture_output=True, env=env).returncode:
        folder = os.path.join(WORK, 'x11')
        if os.path.isdir(folder):
            shutil.rmtree(folder)
        x11_libraries(folder)
        env['LD_LIBRARY_PATH'] = os.pathsep.join(x for x in (folder, env.get('LD_LIBRARY_PATH')) if x)
    return env


def draw_icon(python, size, target):
    """The app's icon (an SVG) as PNG, or as an .ico with all sizes."""
    code = ('import sys\nfrom PySide6.QtGui import QGuiApplication, QImage, QPainter\nfrom PySide6.QtSvg import QSvgRenderer\n'
            'from PySide6.QtCore import QRectF\nfrom PIL import Image\napp = QGuiApplication(["x"])\nsvg, size, out = sys.argv[1], '
            'int(sys.argv[2]), sys.argv[3]\nim = QImage(size, size, QImage.Format.Format_RGBA8888)\nim.fill(0)\np = QPainter(im)\n'
            'p.setRenderHint(QPainter.RenderHint.Antialiasing)\nQSvgRenderer(svg).render(p, QRectF(0, 0, size, size))\np.end()\n'
            'pic = Image.frombytes("RGBA", (size, size), bytes(im.constBits()))\n'
            'pic.save(out, **({"sizes": [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]} if out.endswith(".ico") else {}))\n')
    run(python, '-c', code, os.path.join(ROOT, 'gui', 'icon.svg'), size, target, env=qt_env(python))


def size_of(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs if not os.path.islink(os.path.join(r, f)))


# ---- Linux ------------------------------------------------------------------------------------------------------------

def x11_libraries(target):
    """The X11 libraries of the list above, out of Ubuntu's packages."""
    wanted, found = set(X11), {}
    for part in ('main', 'universe'):
        index = fetch(f'{UBUNTU}/dists/{SERIES}/{part}/binary-amd64/Packages.gz', f'Packages-{SERIES}-{part}.gz')
        with gzip.open(index, 'rt', encoding='utf-8') as f:
            for block in f.read().split('\n\n'):
                fields = dict(x.split(': ', 1) for x in block.split('\n') if ': ' in x and not x.startswith(' '))
                if fields.get('Package') in wanted:
                    found[fields['Package']] = fields
    if wanted - set(found):
        sys.exit(f'Not in Ubuntu {SERIES}: {", ".join(sorted(wanted - set(found)))}')
    os.makedirs(target)
    for name, fields in sorted(found.items()):
        path = fetch(f'{UBUNTU}/{fields["Filename"]}', sha256=fields['SHA256'])
        with open(path, 'rb') as f:
            b = f.read()
        at = 8                                             # a .deb is an "ar" archive with a data.tar.* in it
        while at < len(b):
            member, length = b[at:at + 16].decode().strip().rstrip('/'), int(b[at + 48:at + 58])
            if member.startswith('data.tar'):
                with tarfile.open(fileobj=io.BytesIO(b[at + 60:at + 60 + length])) as t:
                    for m in t.getmembers():
                        file = os.path.basename(m.name)
                        if m.issym() and re.search(r'\.so\.\d+$', file):
                            real = t.extractfile(next(x for x in t.getmembers() if os.path.basename(x.name) == m.linkname))
                            with open(os.path.join(target, file), 'wb') as f:
                                f.write(real.read())
            at += 60 + length + (length & 1)


APPRUN = '''#!/bin/sh
# Starts the app from the mounted AppImage with its own Python; only the system's graphics driver is used from outside.
here=$(dirname -- "$(readlink -f -- "$0")")
export UCMODTOOL_BUNDLE="${APPIMAGE:-$here/AppRun}"
unset PYTHONHOME PYTHONPATH QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH
# Without a running Wayland session Qt would first try it and complain.
if [ -n "${DISPLAY:-}" ] && [ ! -S "${XDG_RUNTIME_DIR:-/nonexistent}/${WAYLAND_DISPLAY:-wayland-0}" ]; then
    case "${WAYLAND_DISPLAY:-}" in /*) ;; *) export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}" ;; esac
fi
exec "$here/python/bin/python3" -s -X utf8 "$here/app/modtool.py" "$@"
'''


def appimage(python):
    folder, home = python_with_packages('linux', python)
    say('AppImage')
    app = put_app(folder, python, home)
    x11_libraries(os.path.join(app, 'x11'))
    own = os.path.join(home, 'bin', 'python3')
    compile_all(own, app, os.path.join(home, 'lib'))
    for name in os.listdir(os.path.join(home, 'bin')):
        if not name.startswith('python') or 'config' in name:
            os.remove(os.path.join(home, 'bin', name))
    with open(os.path.join(folder, 'AppRun'), 'w', encoding='utf-8') as f:
        f.write(APPRUN)
    os.chmod(os.path.join(folder, 'AppRun'), 0o755)
    with open(os.path.join(folder, 'uncharted-modtool.desktop'), 'w', encoding='utf-8') as f:
        f.write(f'[Desktop Entry]\nType=Application\nName={TITLE}\nComment=Models, textures and mods for the Uncharted games\n'
                'Exec=AppRun\nIcon=uncharted-modtool\nTerminal=false\nCategories=Game;Utility;\n'
                f'X-AppImage-Version={version()}\n')
    draw_icon(python, 256, os.path.join(folder, 'uncharted-modtool.png'))
    shutil.copy(os.path.join(folder, 'uncharted-modtool.png'), os.path.join(folder, '.DirIcon'))
    # The app must start from what is in the package alone.
    check = ('import sys; sys.path.insert(0, sys.argv[1]); import modtool; modtool.missing_libraries(); '
             'import PySide6.QtOpenGLWidgets, PySide6.QtSvg, numpy, PIL.Image, gui.app')
    run(own, '-s', '-c', check, app, env={'PATH': '/usr/bin:/bin', 'HOME': WORK, 'UCMODTOOL_BUNDLE': 'x'})
    print(f'  unpacked: {size_of(folder) / 2**20:.0f} MB')
    tool = fetch(APPIMAGETOOL)
    os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f'{NAME}-{version()}-x86_64.AppImage')
    run(tool, '--no-appstream', '--runtime-file', fetch(RUNTIME, 'runtime-x86_64'), folder, out,
        env={**os.environ, 'APPIMAGE_EXTRACT_AND_RUN': '1', 'ARCH': 'x86_64'}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    os.chmod(out, 0o755)
    return out


# ---- Windows ----------------------------------------------------------------------------------------------------------

RESOURCES = '''1 ICON "app.ico"
1 24 "app.manifest"
1 VERSIONINFO
FILEVERSION {numbers}
PRODUCTVERSION {numbers}
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904B0"
    BEGIN
      VALUE "FileDescription", "{title}"
      VALUE "ProductName", "{title}"
      VALUE "FileVersion", "{version}"
      VALUE "ProductVersion", "{version}"
      VALUE "OriginalFilename", "{file}"
      VALUE "LegalCopyright", "GPL-2.0-or-later"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
'''
MANIFEST = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security></trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
  </windowsSettings></application>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
    <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/></application></compatibility>
</assembly>
'''


def windows(python):
    folder, home = python_with_packages('windows', python)
    say('Windows .exe')
    app = put_app(folder, python, home)
    # (.pyc files are the same on both systems, but only for the same Python version: made with the Linux one of this build)
    own = own_python(python)
    if own:
        compile_all(own, app, os.path.join(home, 'Lib'))
    for name in os.listdir(app):                           # modtool.py lies beside python\\, where the start program looks
        shutil.move(os.path.join(app, name), folder)
    os.rmdir(app)
    print(f'  unpacked: {size_of(folder) / 2**20:.0f} MB')

    make = fresh('launcher')
    out = os.path.join(DIST, f'{NAME}-{version()}.exe')
    draw_icon(python, 256, os.path.join(make, 'app.ico'))
    numbers = (re.findall(r'\d+', version()) + ['0'] * 4)[:4]
    with open(os.path.join(make, 'app.manifest'), 'w', encoding='utf-8') as f:
        f.write(MANIFEST)
    with open(os.path.join(make, 'app.rc'), 'w', encoding='utf-8') as f:
        f.write(RESOURCES.format(numbers=','.join(numbers), title=TITLE, version=version(), file=os.path.basename(out)))
    start = os.path.join(make, 'start.exe')
    run(python, '-m', 'ziglang', 'cc', '-target', 'x86_64-windows-gnu', '-O2', '-municode', '-Wl,--subsystem,windows', '-s',
        os.path.join(HERE, 'launcher.c'), 'app.rc', '-lgdi32', '-lshell32', '-lole32', '-o', start, cwd=make,
        env={**os.environ, 'ZIG_GLOBAL_CACHE_DIR': os.path.join(WORK, 'zig'), 'ZIG_LOCAL_CACHE_DIR': os.path.join(WORK, 'zig')})

    print('  packing ...', flush=True)
    files = sorted(os.path.relpath(os.path.join(r, f), folder).replace(os.sep, '/') for r, _, fs in os.walk(folder) for f in fs)
    data, check, total = io.BytesIO(), hashlib.sha256(), 0
    for name in files:
        with open(os.path.join(folder, *name.split('/')), 'rb') as f:
            raw = f.read()
        c = zlib.compressobj(9, zlib.DEFLATED, -15)
        packed = c.compress(raw) + c.flush()
        path = name.encode()
        entry = struct.pack('<H', len(path)) + path + struct.pack('<II', len(raw), len(packed))
        data.write(entry + packed)
        check.update(entry + hashlib.sha256(raw).digest())
        total += len(raw)
    os.makedirs(DIST, exist_ok=True)
    with open(start, 'rb') as f:
        program = f.read()
    with open(out, 'wb') as f:
        f.write(program)
        f.write(data.getvalue())
        f.write(struct.pack('<QII', len(program), len(files), (total >> 20) + 1) + check.hexdigest()[:16].encode() + b'UCMODEXE')
    return out


def own_python(python):
    """A Python of the packaged version that runs here, for compiling ahead."""
    if not sys.platform.startswith('linux'):
        return None
    folder = os.path.join(WORK, 'python-here')
    exe = os.path.join(folder, 'python', 'bin', 'python3')
    if not os.path.isfile(exe):
        os.makedirs(folder, exist_ok=True)
        unpack_python('linux', folder)
    return exe


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('what', nargs='*', choices=[[], 'appimage', 'windows'], help='default: both')
    a.add_argument('--clean', action='store_true', help='forget earlier downloads')
    args = a.parse_args()
    what = args.what or (['appimage', 'windows'] if sys.platform.startswith('linux') else ['windows'])
    if 'appimage' in what and not sys.platform.startswith('linux'):
        sys.exit('The AppImage can only be made on Linux.')
    if args.clean and os.path.isdir(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK, exist_ok=True)
    python = tools()
    made = [{'appimage': appimage, 'windows': windows}[w](python) for w in what]
    say('Done')
    for path in made:
        print(f'  {path}   {os.path.getsize(path) / 2**20:.0f} MB')


if __name__ == '__main__':
    main()
