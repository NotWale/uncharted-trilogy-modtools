# SPDX-License-Identifier: GPL-2.0-or-later
"""What the app knows without a window: settings, the index of the games' models and textures, mods, previews."""
import glob
import hashlib
import json
import os
import re
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
# The AppImage or .exe this runs from, or '' (started from its folder). A package cannot be written to: mods, models and
# the Blender script then live in a folder of their own (data_dir).
BUNDLE = os.environ.get('UCMODTOOL_BUNDLE', '')
import ucmt  # noqa: E402
from . import looks  # noqa: E402

GAMES = {'u1': ('Uncharted 1', 'u1data'), 'u2': ('Uncharted 2', 'u2data'), 'u3': ('Uncharted 3', 'u3data')}

def config_dir():
    if os.name == 'nt':
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'uncharted-modtool')


def cache_dir():
    if os.name == 'nt':
        return os.path.join(os.environ.get('LOCALAPPDATA') or config_dir(), 'uncharted-modtool', 'cache')
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return os.path.join(base, 'uncharted-modtool')


class Settings(dict):
    """settings.json; missing folders are looked for next to the tool."""

    def __init__(self):
        super().__init__(game_dir='', port_dir='', game='u3', enabled=[], order=[], parts={}, last_open='', last_save='', data_dir='',
                         unpatched=False, second_dir='')
        self.path = os.path.join(config_dir(), 'settings.json')
        try:
            with open(self.path, encoding='utf-8') as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass
        if not BUNDLE:
            self['data_dir'] = ROOT                        # (remembered, so a packaged version goes on with the same mods)
        else:
            usual = os.path.join(documents(), 'Uncharted ucmod Tool')
            unused = self['data_dir'] == usual and not any(
                os.listdir(os.path.join(usual, d)) for d in ('mods', 'models') if os.path.isdir(os.path.join(usual, d)))
            if unused or not os.path.isdir(self['data_dir']):
                self['data_dir'] = beside() or usual
        use_data_dir(self['data_dir'])
        if not is_port_dir(self['port_dir']):
            self['port_dir'] = find_port_dir()
        if not is_game_dir(self['game_dir']):
            self['game_dir'] = find_game_dir(self['port_dir'])

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self, f, indent=2)
        os.replace(tmp, self.path)


def documents():
    """The user's documents folder."""
    try:
        from PySide6.QtCore import QStandardPaths
        path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    except ImportError:
        path = ''
    return os.path.normpath(path or os.path.expanduser('~'))


def beside():
    """The folder of the AppImage or .exe, if it holds mods already (put into the old folder, or on a stick); from dist/
    also the tool's folder around it."""
    folder = os.path.dirname(os.path.abspath(BUNDLE))
    around = [folder] + ([os.path.dirname(folder)] if os.path.basename(folder) == 'dist' else [])
    return next((d for d in around if os.path.isdir(os.path.join(d, 'mods')) and os.access(d, os.W_OK)), '')


def neighbours():
    """Folders in which the game and the port are looked for."""
    near = [os.path.dirname(ROOT)] if not BUNDLE else []
    if BUNDLE:
        here = os.path.dirname(os.path.abspath(BUNDLE))
        near += [here, os.path.dirname(here), os.path.dirname(os.path.abspath(data_dir()))]
    home = os.path.expanduser('~')
    # (not a whole drive or everybody's home folders)
    return [d for d in dict.fromkeys(near) if d not in (home, os.path.dirname(home)) and os.path.dirname(d) != d]


def folders_near(depth, seconds=1.5):
    """The folders in the neighbours, down to a depth, nearest first; stops when it takes too long (a network drive)."""
    until = time.monotonic() + seconds
    level = neighbours()
    for _ in range(depth):
        below = []
        for folder in level:
            try:
                inside = sorted(e.path for e in os.scandir(folder) if e.is_dir() and not e.name.startswith('.'))
            except OSError:
                continue
            for d in inside:
                if time.monotonic() > until:
                    return
                yield d
            below += inside
        level = below


_data = [ROOT]


def data_dir():
    return _data[0]


def use_data_dir(path):
    """Where mods, models and textures are; a package also puts its guide and the Blender script there."""
    _data[0] = path
    if not BUNDLE:
        return
    try:
        for folder in ('mods', 'models', 'blender'):
            os.makedirs(os.path.join(path, folder), exist_ok=True)
        note = os.path.join(path, 'blender', '.shipped')
        old = ''
        if os.path.isfile(note):
            with open(note, encoding='utf-8') as f:
                old = f.read()
        for rel in ('README.md', os.path.join('blender', 'fit_character.py')):
            with open(os.path.join(ROOT, rel), 'rb') as f:
                new = f.read()
            target = os.path.join(path, rel)
            have = None
            if os.path.isfile(target):
                with open(target, 'rb') as f:
                    have = f.read()
            if have == new:
                continue
            if have is not None and rel.endswith('.py') and hashlib.md5(have).hexdigest() != old:
                target = target[:-3] + ' (new version).py'         # (the user's own changes stay)
            with open(target, 'wb') as f:
                f.write(new)
            if rel.endswith('.py') and not target.endswith('(new version).py'):
                with open(note, 'w', encoding='utf-8') as f:
                    f.write(hashlib.md5(new).hexdigest())
    except OSError:
        pass                                               # (a folder that cannot be written: saving will say so)


def loads_mods(port):
    """Whether this build of the port has the .ucmod loader: its program knows the variable the mods are given in."""
    for name in ('bb-probe.exe', 'bb-probe'):
        for folder in ('bin', 'out', '.'):
            path = os.path.join(port, folder, name)
            if os.path.isfile(path):
                with open(path, 'rb') as f:
                    return b'BB_MOD_PATCHES' in f.read()
    return True                                            # (unknown layout: the log tells afterwards)


def start_script():
    return 'Play Uncharted.exe' if os.name == 'nt' else 'play.sh'


def is_game_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, 'eboot.bin')) and not is_second_dir(path)


def is_second_dir(path):
    return os.path.isfile(os.path.join(path, ucmt.MARKER))


def second_dir(settings):
    """The second game folder, for a port without the .ucmod loader: the chosen one, else beside the game."""
    if settings['second_dir']:
        return settings['second_dir']
    game = os.path.abspath(settings['game_dir'])
    parent = os.path.dirname(game)
    if os.access(parent, os.W_OK):
        return os.path.join(parent, os.path.basename(game) + ' with mods')
    return os.path.join(data_dir(), 'Game with mods')


def second_dir_problem(path, game):
    """Why this cannot be the second game folder, or ''."""
    path, game = os.path.realpath(path), os.path.realpath(game)
    if os.path.join(path, '').startswith(os.path.join(game, '')) or os.path.join(game, '').startswith(os.path.join(path, '')):
        return 'it must not lie in the game folder, or around it'
    if os.path.isfile(path) or os.path.isdir(path) and os.listdir(path) and not is_second_dir(path):
        return 'it has other files in it: choose a new or an empty folder'
    return ''


def second_dir_ready(path, game, files):
    """Whether it already holds just these mods."""
    m = ucmt.read_marker(path)
    try:
        return bool(m.get('inputs')) and m.get('game') == os.path.realpath(game) and m['inputs'] == ucmt.mount_inputs(files) and \
            all(os.path.isfile(os.path.join(path, *rel.split('/'))) for rel in ['eboot.bin', *m.get('files', {})])
    except OSError:
        return False


def own_folder_in_launcher(port, game):
    """Windows: a folder set for this one game in the port's launcher, which wins over the one given at the start."""
    if os.name != 'nt':
        return ''
    for path in (os.path.join(port, 'launcher_settings.json'),
                 os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'uncharted-launcher', 'settings.json')):
        if os.path.isfile(path):
            try:
                with open(path, encoding='utf-8-sig') as f:
                    return str(json.load(f).get(f'game_dir_{game}') or '').strip()
            except (OSError, ValueError, AttributeError):
                return ''
    return ''


def is_port_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, start_script()))


def find_port_dir():
    found = [d for d in folders_near(1) if is_port_dir(d)]
    return max(found, key=lambda d: os.path.getmtime(os.path.join(d, start_script())), default='')


def find_game_dir(port):
    try:
        with open(os.path.join(port, 'game_dir.txt'), encoding='utf-8') as f:
            path = f.read().strip()
        if is_game_dir(path):
            return path
    except OSError:
        pass
    for d in folders_near(2):
        if is_game_dir(d) and any(os.path.isdir(os.path.join(d, g[1])) for g in GAMES.values()):
            return d
    return ''


# ---- the index ------------------------------------------------------------------------------------------------------

INDEX_VERSION = 5


def actor_paks(game_dir, game):
    root = os.path.join(game_dir, GAMES[game][1], 'build', 'main')
    return sorted(glob.glob(os.path.join(root, 'actor*', 'ps4', '*.pak')))


def load_index(game_dir, game, progress=lambda done, total: None, use_cache=True):
    """One game: {'models': {pak name: {'path', 'pieces', 'bones', 'human'}}, 'characters': [looks.characters()],
    'textures': {name: {'key', 'fmt', 'paks'}}, 'paks': {pak name: relative path}}."""
    files = actor_paks(game_dir, game)
    stamp = [INDEX_VERSION, os.path.abspath(game_dir), len(files), int(max((os.path.getmtime(f) for f in files), default=0))]
    store = os.path.join(cache_dir(), f'index-{game}.json')
    if use_cache:
        try:
            with open(store, encoding='utf-8') as f:
                data = json.load(f)
            if data['stamp'] == stamp:
                return data
        except (OSError, ValueError, KeyError):
            pass
    models, by_key, paks, humans, skeleton = {}, {}, {}, {}, {}
    for i, path in enumerate(files):
        if i % 20 == 0:
            progress(i, len(files))
        try:
            pak = ucmt.Pak(path)
        except (ValueError, OSError, IndexError, struct.error):
            continue
        name = os.path.splitext(os.path.basename(path))[0]
        rel = os.path.relpath(path, game_dir).replace(os.sep, '/')
        paks[name] = rel
        for page, off, _ in pak.items_of('JOINT_HIERARCHY')[:1]:
            try:
                sk = ucmt.Skeleton(pak, page, off)
                humans[sk.id.hex()] = {'l_elbow', 'l_knee'} <= set(sk.names)
                skeleton[name] = sk.id.hex()
            except (ValueError, IndexError, struct.error):
                pass
        if pak.items_of('GEOMETRY_1'):
            ids = ucmt.model_skeleton_ids(pak)
            skeleton.setdefault(name, ids[0].hex() if ids else '')
            models[name] = {'path': rel, 'pieces': [n for n, far, _ in ucmt.read_pieces(pak).values() if not far],
                            'bones': most_bones(pak)}
        for page, off, _ in pak.items_of('VRAM_DESC'):
            t = ucmt.Texture(pak, page, off)
            if t.faces != 1:
                continue
            e = by_key.setdefault(t.key, {'name': ucmt.safe_name(t.art_path), 'key': t.key, 'fmt': t.fmt_name, 'paks': []})
            if name not in e['paks']:
                e['paks'].append(name)
    textures = {}
    for e in by_key.values():      # different textures can share a file name: a number after the second and later
        name, n = e['name'], 2
        while name in textures:
            name = f'{e["name"]} ({n})'
            n += 1
        textures[name] = e
    for name, m in models.items():
        m['human'] = humans.get(skeleton.get(name), False)
    known = dict(models)
    for name in skeleton:          # (packs that only hold a skeleton, for the looks built on them)
        known.setdefault(name, {'path': paks[name], 'pieces': [], 'bones': 0, 'human': humans.get(skeleton[name], False)})
    data = {'stamp': stamp, 'models': models, 'textures': textures, 'paks': paks,
            'characters': looks.characters(game_dir, GAMES[game][1], game, known)}
    os.makedirs(cache_dir(), exist_ok=True)
    with open(store, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    return data


def most_bones(pak):
    """How many bones the model uses: a person has many, a watch has a few."""
    used = set()
    for m in ucmt.read_submeshes(pak):
        if m.skin and not m.far:
            used.update(np.unique(m.skin[1]).tolist())
    return len(used)


def characters_with(index, paks):
    """The characters that show one of these paks, those with the most of them first."""
    def score(c):
        shown = {p[0] for s in c['slots'] for o in s['options'][:1] for p in o}
        return len(shown & set(paks)) / (len(shown | set(paks)) or 1)
    found = [(score(c), c) for c in index['characters']]
    return [c for n, c in sorted(((n, c) for n, c in found if n > 0), key=lambda x: -x[0])]


def chosen_parts(character, choice):
    """[[pak, piece], ...] for the option numbers chosen in the slots (-1: nothing)."""
    out = []
    for i, s in enumerate(character['slots']):
        k = choice[i] if i < len(choice) else first_choice(s)
        if 0 <= k < len(s['options']):
            out += [p for p in s['options'][k] if p not in out]
    return out


def first_choice(slot):
    return next((k for k, o in enumerate(slot['options']) if o), 0)


# ---- mods -----------------------------------------------------------------------------------------------------------

def mods_dir():
    return os.path.join(data_dir(), 'mods')


read_ucmod = ucmt.read_ucmod


class Mod:
    """mods/<name>/ (what make-mod wrote, can be rebuilt) and/or mods/<name>.ucmod (what the game loads)."""

    def __init__(self, name):
        self.name = name
        self.folder = os.path.join(mods_dir(), name)
        self.file = os.path.join(mods_dir(), name + '.ucmod')
        self.manifest, self.files, self.error = {}, {}, ''
        self.stamp = int(os.path.getmtime(self.file)) if os.path.isfile(self.file) else 0
        try:
            with open(os.path.join(self.folder, 'mod.json'), encoding='utf-8') as f:
                self.manifest = json.load(f)
        except (OSError, ValueError):
            pass
        if os.path.isfile(self.file):
            try:
                self.files = read_ucmod(self.file)
            except (ValueError, OSError, struct.error, UnicodeDecodeError) as e:
                self.error = str(e)

    @property
    def editable(self):
        return bool(self.manifest)

    @property
    def packed(self):
        return os.path.isfile(self.file) and not self.error

    @property
    def outdated(self):
        """The folder was changed after the .ucmod was made."""
        if not self.editable:
            return False
        if not os.path.isfile(self.file):
            return True
        newest = max(os.path.getmtime(os.path.join(r, f)) for r, _, fs in os.walk(self.folder) for f in fs)
        return newest > os.path.getmtime(self.file) + 1

    def games(self):
        out = {g for g, (_, d) in GAMES.items() if any(f.startswith(d + '/') for f in self.files)}
        for e in self.manifest.get('meshes', []):
            out |= {g for g, (_, d) in GAMES.items() if e['paks'][0].startswith(d + '/')}
        for e in self.manifest.get('textures', []):
            out |= {g for g, (_, d) in GAMES.items() if e['pak'].startswith(d + '/')}
        return sorted(out)

    def models(self):
        """Relative paths of the changed models, the ones edited (not their dirty copies) first."""
        first = [e['paks'][0] for e in self.manifest.get('meshes', [])]
        first += [e['pak'] for e in self.manifest.get('textures', [])]
        rest = [f for f in self.files if '/actor' in f]
        grown = [f for f in rest if self.files[f]['inserts']]
        return list(dict.fromkeys([f for f in first if f in grown] + first + grown + rest))

    def summary(self):
        lines = []
        for e in self.manifest.get('meshes', []):
            names = [os.path.basename(p)[:-4] for p in e['paks']]
            lines.append('model    ' + names[0] + (f'  (+ {", ".join(names[1:])})' if len(names) > 1 else ''))
        for e in self.manifest.get('textures', []):
            lines.append('texture  ' + os.path.splitext(os.path.basename(e['image']))[0])
        if not lines:
            lines = [os.path.basename(f) for f in self.files]
        return lines


def list_mods():
    names = set()
    if os.path.isdir(mods_dir()):
        for e in os.scandir(mods_dir()):
            if e.is_dir() and os.path.isfile(os.path.join(e.path, 'mod.json')):
                names.add(e.name)
            elif e.is_file() and e.name.endswith('.ucmod'):
                names.add(e.name[:-6])
    return [Mod(n) for n in sorted(names, key=str.casefold)]


def overlap(a, b):
    """Files that two mods both change in the same places."""
    out = []
    for f in a.files:
        if f in b.files:
            spans = [(o, o + n) for o, n, _ in a.files[f]['ranges']]
            if a.files[f]['inserts'] and b.files[f]['inserts'] or \
                    any(s < o + n and o < e for o, n, _ in b.files[f]['ranges'] for s, e in spans):
                out.append(f)
    return out


def exclusive(a, b):
    """True when both edit the same model: half of one and half of the other would be a broken model."""
    files = overlap(a, b)
    if not files:
        return False
    if not a.manifest or not b.manifest:                   # (made elsewhere: what the bytes are is not known)
        return True
    edits = [{p for e in m.manifest.get('meshes', []) for p in e['paks']} for m in (a, b)]
    return any(f in edits[0] and f in edits[1] for f in files)


def conflicts(mods):
    """Sentences about enabled mods that change the same things (later ones win)."""
    out = []
    for i, a in enumerate(mods):
        for b in mods[i + 1:]:
            what = sorted({os.path.basename(f)[:-4] for f in overlap(a, b)})
            if what:
                more = f' and {len(what) - 2} more' if len(what) > 2 else ''
                out.append(f'“{b.name}” overrides parts of “{a.name}” ({", ".join(what[:2])}{more})')
    return out


def valid_name(text):
    return re.sub(r'-+', '-', re.sub(r'[^A-Za-z0-9._-]+', '-', text.strip())).strip('-.')


# ---- previews -------------------------------------------------------------------------------------------------------

class Patches:
    """The changes of some .ucmod files, for looking at models as the game will show them."""

    def __init__(self, paths):
        self.files = {}
        for p in paths:
            for rel, t in read_ucmod(p, True).items():
                old = self.files.get(rel)
                if old and not (old['inserts'] and t['inserts']):
                    t = {'size': t['size'], 'ranges': old['ranges'] + t['ranges'], 'inserts': t['inserts'] or old['inserts']}
                self.files[rel] = t

    def pak(self, game_dir, rel):
        t = self.files.get(rel)
        path = os.path.join(game_dir, *rel.split('/'))
        if not t or os.path.getsize(path) != t['size']:
            return ucmt.Pak(path)
        with open(path, 'rb') as f:
            data = bytearray(f.read())
        for off, n, new in t['ranges']:
            data[off:off + n] = new
        at, parts = 0, []
        for off, _n, new in t['inserts']:
            parts += [bytes(data[at:off]), new]
            at = off
        folder = os.path.join(cache_dir(), 'preview')
        os.makedirs(folder, exist_ok=True)
        tmp = os.path.join(folder, os.path.basename(path))
        with open(tmp, 'wb') as f:
            f.write(b''.join(parts) + bytes(data[at:]))
        pak = ucmt.Pak(tmp)
        return pak

    def texture_bytes(self, game_dir, tex, raw):
        rel = os.path.relpath(tex.pak.path, game_dir).replace(os.sep, '/')
        t = self.files.get(rel)
        if not t or t['inserts']:
            return raw
        start, raw = tex.pak.data_start + tex.data_off, bytearray(raw)
        for off, n, new in t['ranges']:
            a, b = max(off, start), min(off + n, start + len(raw))
            if a < b:
                raw[a - start:b - start] = new[a - off:b - off]
        return bytes(raw)


class Library:
    """Reads models and textures of one game folder for the preview (one thread at a time)."""

    def __init__(self, game_dir):
        self.game_dir = game_dir
        self.streams, self.shifts, self.skeletons = {}, {}, {}
        self.images = {}     # (key, size) -> RGBA array, unpatched only

    def path(self, rel):
        return os.path.join(self.game_dir, *rel.split('/'))

    def streams_for(self, path):
        game = next((d for _, d in GAMES.values() if f'/{d}/' in path.replace(os.sep, '/')), '')
        if game not in self.streams:
            self.streams[game] = ucmt.Streams(path)
        return self.streams[game]

    def image(self, tex, streams, size, patches=None):
        full, _ = streams.find(tex)
        use = full or tex
        key = (tex.key, size)
        if patches is None and key in self.images:
            return self.images[key]
        raw = use.read()
        if patches is not None:
            raw = patches.texture_bytes(self.game_dir, use, raw)
        use.read = lambda: raw           # (texture_image reads through this)
        try:
            im = np.asarray(ucmt.texture_image(use, size).convert('RGBA'))
        finally:
            del use.read
        if patches is None:
            if len(self.images) > 60:
                self.images.clear()
            self.images[key] = im
        return im

    def texture(self, entry, game_rel, patches=None, size=2048):
        """(RGBA array, info dict, Texture) of an index entry at up to 2048 pixels."""
        pak = ucmt.Pak(self.path(game_rel))
        tex = next(t for t in (ucmt.Texture(pak, p, o) for p, o, _ in pak.items_of('VRAM_DESC')) if t.key == entry['key'])
        streams = self.streams_for(pak.path)
        full, where = streams.find(tex)
        use = full or tex
        return self.image(tex, streams, size, patches), {
            'size': f'{use.width} x {use.height}', 'format': use.fmt_name, 'mips': use.mips}, use

    def cloth_shift(self, body, rel):
        """Moving hair and clothes stand where the body's joints are (see ucmt.cloth_offset)."""
        if body is None or body == rel or 'cloth' not in rel.rsplit('/', 1)[-1]:
            return 0
        if (body, rel) not in self.shifts:
            for r in (body, rel):
                if r not in self.skeletons:
                    self.skeletons[r] = ucmt.find_skeleton(ucmt.Pak(self.path(r)))
            a, b = self.skeletons[body], self.skeletons[rel]
            self.shifts[body, rel] = ucmt.cloth_offset(a, b).astype('f') if a and b and 'pelvis' not in b.names else 0
        return self.shifts[body, rel]

    def model(self, parts_wanted, patches=None, size=1024, stop=lambda: False):
        """{'parts': [draw parts], 'info': {...}} of [(relative path, pieces or None for all), ...]. A part: interleaved
        position, normal, UV of its triangle corners (float32 x 8), colour, image index or None, alpha mode."""
        parts, images, number = [], [], {}
        info = {'triangles': 0, 'vertices': 0, 'materials': [], 'textures': [], 'bones': 0}
        body = next((rel for rel, _ in parts_wanted if 'cloth' not in rel.rsplit('/', 1)[-1]), None)
        for rel, wanted in parts_wanted:
            path, shift = self.path(rel), self.cloth_shift(body, rel)
            pak = patches.pak(self.game_dir, rel) if patches else ucmt.Pak(path)
            streams = self.streams_for(path)
            materials = ucmt.read_materials(pak)
            resident = {}
            for p, o, _ in pak.items_of('VRAM_DESC'):
                t = ucmt.Texture(pak, p, o)
                resident[t.key] = t
            for m in ucmt.read_submeshes(pak):
                if stop():
                    return None
                if m.far or wanted is not None and m.piece not in wanted or 'shadowblocker' in m.material:
                    continue
                tri = m.tris.reshape(-1, 3).astype(np.int64)
                tri = tri[(tri[:, 0] != tri[:, 1]) & (tri[:, 1] != tri[:, 2]) & (tri[:, 0] != tri[:, 2])]
                if not len(tri):
                    continue
                corner = tri.ravel()
                s = m.streams
                n = s[ucmt.SEM_NORMAL][:, :3] if ucmt.SEM_NORMAL in s else np.zeros((m.vertices, 3), 'f')
                uv = s.get(ucmt.SEM_UV, s.get(ucmt.SEM_UV2))
                uv = uv[:, :2] if uv is not None else np.zeros((m.vertices, 2), 'f')
                data = np.concatenate([s[ucmt.SEM_POS][:, :3] + shift, n, uv], 1).astype('<f4')[corner]
                mat = materials.get(m.material, {'textures': [], 'params': {}})

                def slot(*names):
                    for sl, key in mat['textures']:
                        if sl in names:
                            return resident.get(key[:-4] if key.endswith('.ndb') else key)
                    return None
                color, alpha = slot(*ucmt.COLOR_SLOTS), slot(*ucmt.ALPHA_SLOTS)
                hair = any(sl == 'HairAlphaMap' for sl, _ in mat['textures']) or m.material.endswith(',hair.fx')
                which = None
                if color or alpha:
                    key = (rel if patches else '', color and color.key, alpha and alpha.key)
                    if key not in number:
                        try:
                            im = self.image(color, streams, size, patches) if color else None
                            if alpha:
                                a = self.image(alpha, streams, size, patches)[..., 1]
                                if im is None:
                                    im = np.full(a.shape + (4,), 128, np.uint8)
                                im = merge_alpha(im, a)
                            elif im is not None:
                                im = im.copy()
                                im[..., 3] = 255
                            number[key] = len(images)
                            images.append(im)
                        except (ValueError, OSError):
                            number[key] = None
                    which = number[key]
                tint = (mat['params'].get('g_colorTint1') or [1, 1, 1])[:3]
                bright = (mat['params'].get('g_colorBrightness1') or [1])[0]
                factor = [min(1.5, max(0.0, c * bright)) for c in tint] if len(tint) == 3 else [1, 1, 1]
                parts.append({'data': data, 'image': which, 'factor': factor,
                              'mode': ('mask' if hair else 'blend') if alpha else 'solid'})
                info['triangles'] += len(tri)
                info['vertices'] += len(np.unique(corner))
                info['materials'].append(m.short.replace(':default', ''))
            info['textures'] += [ucmt.safe_name(t.art_path) for t in resident.values() if t.faces == 1]
        return {'parts': parts, 'images': images, 'info': info}


def merge_alpha(im, a):
    from PIL import Image
    h, w = max(im.shape[0], a.shape[0]), max(im.shape[1], a.shape[1])
    if im.shape[:2] != (h, w):
        im = np.asarray(Image.fromarray(im).resize((w, h)))
    if a.shape != (h, w):
        a = np.asarray(Image.fromarray(a).resize((w, h)))
    im = im.copy()
    im[..., 3] = a
    return im


def glb_objects(path):
    """Names of the mesh objects in a .glb (quick: only its JSON part is read)."""
    with open(path, 'rb') as f:
        head = f.read(20)
        if head[:4] != b'glTF':
            raise ValueError('This is not a .glb file (in Blender: Export > glTF 2.0, format glTF Binary).')
        doc = json.loads(f.read(struct.unpack_from('<I', head, 12)[0]))
    return [n.get('name', '') for n in doc.get('nodes', []) if 'mesh' in n], doc


def glb_content(path, folder):
    """({colour texture: (names of the parts that show it, whether its picture comes from the file)}, notes) of a .glb with
    parts of game characters."""
    parts, notes = ucmt.read_glb_parts(path, folder)
    return ucmt.part_pictures(parts), notes


def glb_changes(path, folder):
    """What the simple import cannot do with a .glb: (new materials or objects with other names in it, {game texture: image}
    painted over)."""
    names = glb_objects(path)[0]
    parts, _ = ucmt.read_glb_parts(path, folder)
    exact = {f'{p.base}.{p.m.short.replace(":default", "").replace(":", "-")}.{p.m.index}' for p in parts}
    bones = {p.name.split(' (')[0] for p in parts}
    return any(p.label for p in parts) or bool(bones & set(names) - exact), ucmt.changed_textures(path, folder)


def log_problems(port_dir, since):
    """What the last game run said about mods: (files changed, [problems]) or None when there is no new log."""
    path = os.path.join(port_dir, 'user', 'last_run.log')
    try:
        if os.path.getmtime(path) < since:
            return None
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = [x.strip()[6:] for x in f if x.startswith('Mods: ')]
    except OSError:
        return None
    bad = [x for x in lines if re.search(r'not patched|not readable|damaged|skipped|replaces what|does not open', x)]
    return sum(' ranges patched' in x for x in lines), bad


def fitted_textures(glb, doc, names):
    """The images fit_character.py saved for the character in this file (its material says which folder), as far as the
    game models have textures of those names: (is it such a character, [files])."""
    fitted, found = False, []
    for m in doc.get('materials', []):
        label = re.match(r'new_character(?: ([\w-]+))?', m.get('name', ''))
        if label:
            fitted = True
            folder = os.path.join(os.path.dirname(os.path.abspath(glb)), 'new_textures', label[1] or '')
            found += [f for f in sorted(glob.glob(os.path.join(folder, '*.png')))
                      if os.path.splitext(os.path.basename(f))[0] in names]
    return fitted, list(dict.fromkeys(found))


def age(path):
    return time.time() - os.path.getmtime(path)
