# SPDX-License-Identifier: GPL-2.0-or-later
"""Whole characters, put together from their pieces the way the games do it.

The games describe a character ("look") in script files under build/main/dc1/ps4: which pieces of which actor paks are
shown on which skeleton, and which of them are picked at random (a soldier's head, a pirate's jacket).
  Uncharted 3: looks.bin (every look), props.bin (*actor-cloth-array*: the jacket, hair or skirt that moves as cloth)
  Uncharted 2: looks.bin and character-variants.bin (soldiers); everybody else is one model
  Uncharted 1: one model each
Multiplayer outfits (Uncharted 3) are torso, legs and hair that share a name.
"""
import itertools
import os
import re
import struct

import ucmt

LOOK, CLOTH_ARRAY = 0xA399FA92, 'actor-cloth-array'
WORDS = (('head', 'Head'), ('hair', 'Hair'), ('ponytail', 'Hair'), ('helmet', 'Headgear'), ('headgear', 'Headgear'),
         ('hat', 'Headgear'), ('mask', 'Mask'), ('shemagh', 'Scarf'), ('torso', 'Torso'), ('jacket', 'Jacket'),
         ('coat', 'Coat'), ('shirt', 'Shirt'), ('legs', 'Legs'), ('pants', 'Trousers'), ('skirt', 'Skirt'),
         ('shoes', 'Shoes'), ('necklace', 'Necklace'), ('ring', 'Ring'), ('backpack', 'Backpack'), ('packs', 'Gear'),
         ('armor', 'Armor'), ('holster', 'Holster'), ('cloth', 'Cloth'), ('body', 'Body'))
NAMES = {'hero': 'Drake', 'mp': 'Multiplayer', 'des': 'desert', 'nr': 'no ring', 'hlst': 'holster', 'civ': 'civilian',
         'sol': 'soldier', 'med': 'medium', 'mg': 'machine gun', 'smg': 'machine gun', 'gdr': 'grenadier', 'pir': 'Pirate',
         'merc': 'Mercenary', 'rpg': 'RPG', 'oss': 'OSS', 'desoss': 'Desert OSS', 'carta': 'Cartagena',
         'cartaciv': 'Cartagena civilian', 'yem': 'Yemen', 'sla': 'Guardian', 'skel': 'skeleton', 'igc': 'cutscene',
         'brsr': 'berserker', 'bed': 'Bedouin', 'nd': 'Naughty Dog', 'udf': 'UDF', 'w': 'with', 'sec': 'security', 'clown': 'clown mask', 'pants': 'trousers'}

OUTFITS = {'u1', 'u2', 'winter', 'desert', 'london', 'french', 'syria', 'divesuit', 'redshirt', 'red', 'fat', 'variation'}

PLACES = {'u1': 'Uncharted 1', 'u2': 'Uncharted 2'} | {w: w.capitalize() for w in ('london', 'syria', 'yemen', 'french', 'colombia', 'drake', 'elena', 'sullivan', 'chloe',
                                      'cutter', 'flynn', 'lazarevic', 'navarro', 'eddy', 'eddie', 'marlowe', 'talbot')}


def pretty(name):
    """hero-london-dirt-01 -> Drake, London dirt 01"""
    words = [NAMES.get(w, w) for w in name.split('-') if w]
    if name.startswith('mp-') and len(words) > 2:
        words = words[1:]
        if words[0] in ('Drake', 'chloe') and words[1] not in OUTFITS:      # (else it only says which skeleton it is)
            words = words[1:]
    if len(words) > 1 and words[0] in ('civilian', 'costume'):
        words = words[1:] + [words[0]]
    first = words[0][:1].upper() + words[0][1:]
    rest = ' '.join(PLACES.get(w, w) for w in words[1:])
    return first + (', ' + rest[0].upper() + rest[1:] if rest else '')


class Script:
    """One of the games' compiled script files."""

    def __init__(self, path):
        with open(path, 'rb') as f:
            self.data = f.read()

    def u32(self, o):
        return struct.unpack_from('<I', self.data, o)[0]

    def u64(self, o):
        return struct.unpack_from('<Q', self.data, o)[0]

    def text(self, o):
        end = self.data.find(b'\0', o)
        return self.data[o:end].decode('ascii', 'replace') if 0 < o < len(self.data) else ''

    def entries(self):
        return [struct.unpack_from('<IIQ', self.data, 0x18 + 16 * i) for i in range(self.u32(0x14))]

    def pairs(self, o):
        """{count, pointer to (text, hash) pairs}: the texts."""
        n, at = self.u32(o), self.u64(o + 8)
        if n > 500 or at + 16 * n > len(self.data):
            return []
        return [self.text(self.u64(at + 16 * k)) for k in range(n)]


class Pieces:
    """Where the named pieces of a game's paks are. models: {pak: {'pieces': [...], ...}}"""

    def __init__(self, models):
        self.models, self.by_hash, self.where = models, {}, {}
        self.cloth_of = lambda name: []
        for pak, m in models.items():
            self.by_hash.setdefault(ucmt.name_hash(pak), pak)
        for pak, m in models.items():
            for piece in m['pieces']:
                self.by_hash[ucmt.name_hash(piece)] = piece
                self.where.setdefault(piece, []).append(pak)

    def find(self, piece, paks=()):
        """(pak, piece), preferring the paks the look loads."""
        found = self.where.get(piece, [])
        pak = next((p for p in found if p in paks), found[0] if found else None)
        return [pak, piece] if pak else None


def options_of(node, pieces, paks):
    """What a node can show: a list of choices, each a list of [pak, piece] (empty: nothing)."""
    kind, value = node
    if kind == 'piece':
        at = pieces.find(value, paks)
        return [[at]] if at else []
    if kind == 'none':
        return [[]]
    inner = [options_of(n, pieces, paks) for n in value]
    if kind == 'one':
        return [c for choices in inner for c in choices]
    inner = [c for c in inner if c]
    return [sum(combo, []) for combo in itertools.islice(itertools.product(*inner), 64)] if inner else []


def label_of(options):
    names = [p[1] for o in options for p in o]
    for word, label in WORDS:
        if names and all(re.search(rf'(^|-){word}s?(-|$)', n) for n in names):
            return label
    return 'Body' if options and any(len(o) > 2 for o in options) else ''


def slot(options):
    unique = []
    for o in options:
        if o not in unique:
            unique.append(o)
    return {'label': label_of(unique), 'options': unique} if any(unique) else None


def uncharted3(folder, pieces):
    looks = Script(os.path.join(folder, 'looks.bin'))
    names = {}
    try:
        with open(os.path.join(folder, 'looks.dci'), encoding='utf-8', errors='replace') as f:
            names = {ucmt.name_hash(n): n for n in re.findall(r'[A-Za-z0-9_*-]+', f.read())}
    except OSError:
        pass
    size = len(looks.data)

    def node(o, depth=0):
        if not o or o + 0x30 > size or depth > 6:
            return 'none', None
        tag, piece = looks.u32(o), looks.u32(o + 4)
        if tag == 0:
            return ('piece', pieces.by_hash.get(piece, '')) if piece else ('none', None)
        every, one = looks.u64(o + 0x10), looks.u64(o + 0x18)
        if one:
            at, n, kind = one, looks.data[o + 0x21], 'one'
        else:
            at, n, kind = every, looks.data[o + 0x20], 'all'
        if not at or at + 8 * n > size:
            return 'none', None
        return kind, [node(looks.u64(at + 8 * k), depth + 1) for k in range(n)]

    cloth = {}
    try:
        props = Script(os.path.join(folder, 'props.bin'))
        for h, _t, o in props.entries():
            if h != ucmt.name_hash(f'*{CLOTH_ARRAY}*'):
                continue
            table, n = props.u64(o), props.u32(o + 8)
            for k in range(min(n, 500)):
                q = table + 24 * k
                at = props.u64(q + 8)
                cloth[props.u32(q)] = [props.text(props.u64(at + 0x30 * j)) for j in range(min(props.u32(q + 16), 9))]
    except (OSError, struct.error):
        pass

    def cloth_of(name):
        return [[c, p] for c in cloth.get(ucmt.name_hash(name), []) if c in pieces.models for p in pieces.models[c]['pieces']]

    out = []
    for h, kind, o in looks.entries():
        name = names.get(h) or pieces.by_hash.get(h)
        if kind != LOOK or not name:
            continue
        count, table = looks.u32(o + 0x20), looks.u64(o + 0x10)
        if not count or count > 60 or table + 8 * count > size:
            continue
        paks = looks.pairs(looks.u64(o + 0x18)) if looks.u64(o + 0x18) else []
        slots = []
        for k in range(count):
            n = node(looks.u64(table + 8 * k))
            for part in (n[1] if n[0] == 'all' else [n]):
                slots.append(slot(options_of(part, pieces, paks)))
        slots = [s for s in slots if s]
        if not slots:                                      # (its model is not in this game's files)
            continue
        have = [p[1] for s in slots for c in s['options'] for p in c]
        for s in slots:                                    # cloth that belongs to a piece comes with it
            s['options'] = [c + [x for p in c for x in cloth_of(p[1]) if x[1] not in have] for c in s['options']]
        have = [p[1] for s in slots for c in s['options'] for p in c]
        extra = [x for x in cloth_of(name) if x[1] not in have]
        slots += [slot([[x]]) for x in extra]
        skeleton = pieces.by_hash.get(looks.u32(o + 4), '')
        out.append({'id': name, 'skeleton': skeleton or (paks[0] if paks else ''), 'slots': slots})
    pieces.cloth_of = cloth_of
    return out


def uncharted2(folder, pieces):
    out, variants = [], Script(os.path.join(folder, 'character-variants.bin'))
    d = variants

    def lists(o, stride):
        return [d.u64(o + 8) + stride * k for k in range(min(d.u32(o), 200))]

    def shown(names, paks=()):
        return [x for x in (pieces.find(n, paks) for n in names) if x]
    random_heads = {d.text(d.u64(q)): d.pairs(d.u64(q + 0x10)) for q in lists(0x60, 0x18)}
    heads = {d.text(d.u64(q)): d.pairs(d.u64(q + 0x10)) for q in lists(0x90, 0x18)}
    for q in lists(0x78, 0x38):
        name, head, body = (d.text(d.u64(q + 16 * k)) for k in range(3))
        choices = [shown(heads.get(h, [h])) for h in random_heads.get(head, [head])]
        slots = [slot([shown([body])]), slot(choices)] + [slot([[x]]) for x in shown(d.pairs(d.u64(q + 0x30)))]
        out.append({'id': name, 'skeleton': 'npc-normal-base', 'slots': [s for s in slots if s]})
    d = Script(os.path.join(folder, 'looks.bin'))
    for q in lists(0x40, 0x30):
        paks = d.pairs(d.u64(q + 0x28))
        slots = [slot([[x]]) for x in shown(d.pairs(d.u64(q + 0x20)), paks)]
        out.append({'id': d.text(d.u64(q)), 'skeleton': d.text(d.u64(q + 0x10)), 'slots': [s for s in slots if s]})
    return out


def by_name(game, models):
    """Characters whose pieces only share a name."""
    out = []

    def add(name, paks):
        slots = [slot([[[p, piece] for piece in models[p]['pieces']]]) for p in paks if p in models]
        if len(slots) > 1:
            out.append({'id': name, 'skeleton': models[paks[0]].get('skeleton', ''), 'slots': [s for s in slots if s]})
    if game == 'u3':
        for torso in [m for m in models if m.startswith('mp-') and m.endswith('-torso')]:
            stem = torso[:-6]
            legs = next((m for m in (stem + '-legs', re.sub(r'-(sword|winter|desert)$', '', stem) + '-legs') if m in models), None)
            hair = next((m for m in (stem + '-hair', re.sub(r'-(u1|u2-reporter|u2-winter|yemen|desert|london)$', '', stem) + '-hair')
                         if m in models), None)
            add(stem, [torso] + [x for x in (legs, hair) if x])
    if game == 'u1':
        for n in ('', '-2', '-3', '-4'):
            add('descendant' + n, ['descendant-skin' + n if n != '-2' else 'descendant-skin', 'descendant-straps01' + n,
                                   'descendant-chains' + n])
    return out


def characters(game_dir, data_folder, game, models):
    """[{'id', 'title', 'human', 'slots': [{'label', 'options': [[[pak, piece], ...], ...]}]}] of one game."""
    folder = os.path.join(game_dir, data_folder, 'build', 'main', 'dc1', 'ps4')
    pieces, found = Pieces(models), []
    try:
        found = {'u2': uncharted2, 'u3': uncharted3}.get(game, lambda *_: [])(folder, pieces)
    except (OSError, struct.error, IndexError):
        pass                                               # (another version of the game: whole models still work)
    found += by_name(game, models)
    out, seen = [], set()
    for c in found:
        if not c['slots'] or c['id'] in seen or not c['id']:
            continue
        seen.add(c['id'])
        c['human'] = bool(models.get(c['skeleton'], {}).get('human') or
                          any(models[p[0]].get('human') for s in c['slots'] for o in s['options'] for p in o))
        out.append(c)
    # Everybody who is one model and in none of the looks (most of Uncharted 1 and 2)
    used = {p[0] for c in out for s in c['slots'] for o in s['options'] for p in o}
    for name, m in models.items():
        loose = re.search(r'-(torso|legs|hair|head|heads|cloth|ring|extras?-?\d*|attachments.*|base|all)$|^mp-kit|^hero-.*head|-fma$|^anim-', name)
        if m.get('human') and name not in used and name not in seen and not loose and len(m['pieces']) == 1 and m['bones'] > 40:
            out.append({'id': name, 'skeleton': '', 'human': True,
                        'slots': [slot([[[name, m['pieces'][0]]] + pieces.cloth_of(name)])]})
    for c in out:
        c['title'] = pretty(c['id'])
        shown = [p[1] for s in c['slots'] for o in s['options'][:1] for p in o]
        # Some go by a role (Talbot is "chasee" when he runs away): the model says who it is.
        if c['human'] and shown and len(c['slots'][0]['options']) == 1 and not re.search(r'(^|-)(all|sol|body|torso|armor)(-|$)', shown[0]):
            who = pretty(shown[0]).split(',')[0]
            if who.lower() not in c['title'].lower() and not c['id'].startswith(('mp-', 'costume-')):
                c['title'] = f'{who}, {c["title"].lower()}'
        c['also'] = ' '.join(sorted({p[1] for s in c['slots'] for o in s['options'] for p in o}))[:2000].lower()
        if c['human'] and c['id'] in models and len(c['slots']) == 1 and not c['slots'][0]['label']:
            c['slots'][0]['label'] = 'Body'
    order = {'Drake': 0, 'Elena': 1, 'Sullivan': 2, 'Chloe': 3, 'Cutter': 4}
    return sorted(out, key=lambda c: (c['id'].startswith(('mp-', 'costume-')), order.get(c['title'].split(',')[0], 9), c['title'].lower()))


def of_model(name, model):
    """A single actor pak as a character: its pieces can be switched, or chosen when they are all the same thing."""
    pieces = model['pieces']
    each = [[[name, p]] for p in pieces]
    if len(pieces) > 1 and label_of(each):
        slots = [slot(each)]
    else:
        slots = [slot([e]) for e in each]
        for s, p in zip(slots, pieces):
            s['label'] = s['label'] or (p if len(pieces) > 1 else '')
    return {'id': name, 'title': name, 'human': model['human'], 'slots': slots}
