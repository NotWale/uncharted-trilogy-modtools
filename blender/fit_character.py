# SPDX-License-Identifier: GPL-2.0-or-later
"""Fits a rigged character onto a game rig exported by ucmt (Blender 4.2 or newer; Scripting tab > Open > Run).

Before running: the game model (saved with the app, or export-mesh) and the new character are both imported, and the new
character's mesh is selected, with its loose parts if it has any (in any order). It may stand anywhere, turned or in
another size.
It needs an armature with weights and human-like bones; bone names of the Source engine, Mixamo and Unreal are known,
others can be added below. What it does:
  0. joins the character's meshes: all on the same armature, and any others you selected (a separate head, hair, clothes)
  1. moves every joint of the character onto the game's joint, bending and stretching the mesh with its own weights
     (the game animates around ITS joints; a knee anywhere else would tear)
  2. renames the vertex groups to the game's bones and binds the mesh to the game's armature
  3. puts all textures and plain colours of the character into one image, moves the UVs to match, and saves the images
     under the names of the game object it will replace (the last lines printed say which one)
Everything is one undo step (Ctrl+Z) except the saved images.

With two characters of the game in the scene (both saved with the app) and one of them selected, that one is put onto the
skeleton of the other instead: same bones, every part stays an object of its own with its material. Delete what you do not
want of either, export both together as one .glb and give it to the app: File > Use a .glb instead of...
"""
import math
import os
import re
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

# ---- settings -----------------------------------------------------------------------------------------------------
SIZE = 1.0          # thickness of body, head and limbs: 1.0 = as in the file, 1.2 = 20 % fatter
KEEP_SHAPE = 0.35  # 0 = every joint exactly on the game's (best movement). Up to about 0.5: nearer to the character's
                    # own proportions, but knees, hips and elbows bend a bit off. Hands and feet stay exact
ROUGH_GREY = 24     # specular strength 0-255 (24 = cloth, dull)
TARGET = ''         # the game object the character will be joined into, e.g. 'hero-london.shirt.8'. Empty: chosen for you
OUT_FOLDER = '//new_textures'   # next to the saved .blend; every character gets a folder in it

# game bone -> the character's bone, one list per naming style; {s} = side. Written small and without . _ : - or spaces
# (ValveBiped.Bip01_L_UpperArm = valvebipedbip01lupperarm). The list that fits best is used.
# Another style: copy a list and put in the names; the script prints them when no list fits.
STYLES = {
    'Source engine (ValveBiped)': (('l', 'r'), {
        'pelvis': 'valvebipedbip01pelvis', 'spinea': 'valvebipedbip01spine', 'spineb': 'valvebipedbip01spine1',
        'spinec': 'valvebipedbip01spine2', 'spined': 'valvebipedbip01spine4', 'neck': 'valvebipedbip01neck1',
        'headb': 'valvebipedbip01head1',
        '_clavicle': 'valvebipedbip01{s}clavicle', '_shoulder': 'valvebipedbip01{s}upperarm',
        '_elbow': 'valvebipedbip01{s}forearm', '_wrist': 'valvebipedbip01{s}hand',
        '_thumba': 'valvebipedbip01{s}finger0', '_thumbb': 'valvebipedbip01{s}finger01', '_thumbc': 'valvebipedbip01{s}finger02',
        '_indexa': 'valvebipedbip01{s}finger1', '_indexb': 'valvebipedbip01{s}finger11', '_indexc': 'valvebipedbip01{s}finger12',
        '_middlea': 'valvebipedbip01{s}finger2', '_middleb': 'valvebipedbip01{s}finger21', '_middlec': 'valvebipedbip01{s}finger22',
        '_ringa': 'valvebipedbip01{s}finger3', '_ringb': 'valvebipedbip01{s}finger31', '_ringc': 'valvebipedbip01{s}finger32',
        '_pinkya': 'valvebipedbip01{s}finger4', '_pinkyb': 'valvebipedbip01{s}finger41', '_pinkyc': 'valvebipedbip01{s}finger42',
        '_upper_leg': 'valvebipedbip01{s}thigh', '_knee': 'valvebipedbip01{s}calf', '_ankle': 'valvebipedbip01{s}foot',
        '_ball': 'valvebipedbip01{s}toe0'}),
    'Mixamo': (('left', 'right'), {
        'pelvis': 'hips', 'spineb': 'spine', 'spinec': 'spine1', 'spined': 'spine2', 'neck': 'neck', 'headb': 'head',
        '_clavicle': '{s}shoulder', '_shoulder': '{s}arm', '_elbow': '{s}forearm', '_wrist': '{s}hand',
        '_thumba': '{s}handthumb1', '_thumbb': '{s}handthumb2', '_thumbc': '{s}handthumb3',
        '_indexa': '{s}handindex1', '_indexb': '{s}handindex2', '_indexc': '{s}handindex3',
        '_middlea': '{s}handmiddle1', '_middleb': '{s}handmiddle2', '_middlec': '{s}handmiddle3',
        '_ringa': '{s}handring1', '_ringb': '{s}handring2', '_ringc': '{s}handring3',
        '_pinkya': '{s}handpinky1', '_pinkyb': '{s}handpinky2', '_pinkyc': '{s}handpinky3',
        '_upper_leg': '{s}upleg', '_knee': '{s}leg', '_ankle': '{s}foot', '_ball': '{s}toebase'}),
    'Unreal Engine': (('l', 'r'), {
        'pelvis': 'pelvis', 'spineb': 'spine01', 'spinec': 'spine02', 'spined': 'spine03', 'neck': 'neck01', 'headb': 'head',
        '_clavicle': 'clavicle{s}', '_shoulder': 'upperarm{s}', '_elbow': 'lowerarm{s}', '_wrist': 'hand{s}',
        '_thumba': 'thumb01{s}', '_thumbb': 'thumb02{s}', '_thumbc': 'thumb03{s}',
        '_indexa': 'index01{s}', '_indexb': 'index02{s}', '_indexc': 'index03{s}',
        '_middlea': 'middle01{s}', '_middleb': 'middle02{s}', '_middlec': 'middle03{s}',
        '_ringa': 'ring01{s}', '_ringb': 'ring02{s}', '_ringc': 'ring03{s}',
        '_pinkya': 'pinky01{s}', '_pinkyb': 'pinky02{s}', '_pinkyc': 'pinky03{s}',
        '_upper_leg': 'thigh{s}', '_knee': 'calf{s}', '_ankle': 'foot{s}', '_ball': 'ball{s}'}),
}
NEEDED = ['pelvis', 'headb'] + [g + x for g in 'lr' for x in ('_shoulder', '_elbow', '_wrist', '_upper_leg', '_knee', '_ankle')]
# where each game bone points (its next joint); bones not listed keep their shape and turn with their parent
NEXT = {'pelvis': 'spinea', 'spinea': 'spineb', 'spineb': 'spinec', 'spinec': 'spined', 'spined': 'neck', 'neck': 'headb'}
for g in 'lr':
    NEXT.update({f'{g}_shoulder': f'{g}_elbow', f'{g}_elbow': f'{g}_wrist', f'{g}_wrist': f'{g}_middlea',
                 f'{g}_upper_leg': f'{g}_knee', f'{g}_knee': f'{g}_ankle',
                 **{f'{g}_{f}{i}': f'{g}_{f}{j}' for f in ('thumb', 'index', 'middle', 'ring', 'pinky')
                    for i, j in ('ab', 'bc')}})
UPRIGHT = {'pelvis', 'headb', 'l_ankle', 'r_ankle'}   # keep the direction they have (belly, head, feet)
# -------------------------------------------------------------------------------------------------------------------


def stop(text):
    raise RuntimeError('\n\n>>> ' + text + '\n')


def plain(name):
    name = re.sub(r'[^a-z0-9]', '', name.lower())
    return re.sub(r'^mixamorig\d*', '', name)


def bone_map(names, game):
    """{character bone: game bone} by the naming style that fits best."""
    have, best = {plain(n): n for n in names}, ('', {})
    for style, (sides, table) in STYLES.items():
        out = {}
        for g, n in table.items():
            for side, word in zip('lr', sides) if g[0] == '_' else (('', ''),):
                bone, target = have.get(n.format(s=word)), side + g
                if bone and target in game:
                    out[bone] = target
        if len(out) > len(best[1]):
            best = (style, out)
    missing = [g for g in NEEDED if g not in best[1].values()]
    if missing:
        print('Bones of this character:', ', '.join(sorted(names)))
        stop(f'No naming style fits this character (closest: {best[0] or "none"}; not found: {", ".join(missing)}).\n'
             'Add a list to STYLES at the top of the script. Its bones are: ' + ', '.join(sorted(names)[:60]))
    print(f'Bone names: {best[0]}, {len(best[1])} bones matched')
    return best[1]


def standing(mesh, old, new, table, back):
    """Turns, scales and moves the character (as a matrix) so it stands where the game's one stands, facing the same way:
    where it was placed in the scene does not matter."""
    pts = {b: old.data.bones[b].head_local for b in table}
    # Mesh and armature may have been moved apart: the placement in which the vertices lie around their bones is right.
    names = [g.name for g in mesh.vertex_groups]
    sums = {}
    for v in mesh.data.vertices:
        e = max(v.groups, key=lambda e: e.weight, default=None)
        if e and names[e.group] in pts:
            c = sums.setdefault(names[e.group], [Vector((0, 0, 0)), 0])
            c[0] += v.co
            c[1] += 1

    def spread(m):
        return sum(((m @ (c / n)) - (old.matrix_world @ pts[b])).length for b, (c, n) in sums.items())
    world = min((mesh.matrix_world.copy(), old.matrix_world.copy()), key=spread)
    src = {b: old.matrix_world @ p for b, p in pts.items()}
    dst = {g: new.matrix_world @ new.data.bones[g].head_local for g in back}
    turn = Matrix.Identity(3)
    up, up_to = src[back['headb']] - src[back['pelvis']], Vector((0, 0, 1))
    if up.angle(up_to) > math.radians(45):                 # lying down (another up axis)
        turn = up.rotation_difference(up_to).to_matrix()
    side = lambda q: (q['l_shoulder'] - q['r_shoulder']).to_2d()
    a = side({g: turn @ src[b] for g, b in back.items()})
    yaw = -a.angle_signed(side(dst)) if a.length > 1e-9 else 0
    if abs(yaw) > math.radians(5):
        turn = Matrix.Rotation(yaw, 3, 'Z') @ turn
    floor = min((turn @ (world @ v.co)).z for v in mesh.data.vertices)
    head = (turn @ src[back['headb']]).z - floor
    k = dst['headb'].z / max(head, 1e-9)
    size = 1.0 if 0.6 < k < 1.7 else k                     # (other units, or a giant: brought to the game's height)
    hip = turn @ src[back['pelvis']] * size
    move = Vector((dst['pelvis'].x - hip.x, dst['pelvis'].y - hip.y, -floor * size))
    place = Matrix.Translation(move) @ Matrix.Diagonal((size, size, size, 1)) @ turn.to_4x4()
    return place @ world, {b: place @ p for b, p in src.items()}


def fit(mesh, old, new):
    names = [g.name for g in mesh.vertex_groups]
    table = bone_map([b.name for b in old.data.bones], new.data.bones)
    # Seams: one vertex per place again (.glb files split them), so the new shading is smooth across them
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.remove_doubles(threshold=1e-5)
    bpy.ops.object.mode_set(mode='OBJECT')
    back = {}
    for b, g in table.items():
        back.setdefault(g, b)
    world, src = standing(mesh, old, new, table, back)
    floor = 0.0
    dst = {b: new.matrix_world @ new.data.bones[g].head_local for b, g in table.items()}
    # KEEP_SHAPE: the character's own joints, scaled to the game's height and standing on the same spot
    if KEEP_SHAPE:
        k = dst[back['headb']].z / max(src[back['headb']].z, 1e-6)
        hip = src[back['pelvis']] * k
        off = Vector((dst[back['pelvis']].x - hip.x, dst[back['pelvis']].y - hip.y, 0))
        exact = ('thumb', 'index', 'middle', 'ring', 'pinky', 'wrist', 'ankle', 'ball')   # hands hold things, feet stand
        for b in dst:
            if not any(t in table[b] for t in exact):
                dst[b] = dst[b].lerp(src[b] * k + off, KEEP_SHAPE)
    maps = {}
    for b in sorted(table, key=lambda n: len(old.data.bones[n].parent_recursive)):
        g = table[b]
        rot, along, axis = Matrix.Identity(3), SIZE, None
        child = NEXT.get(g)
        while child and child not in back:
            child = NEXT.get(child)
        child = back.get(child)
        if g not in UPRIGHT and child:
            a, c = src[child] - src[b], dst[child] - dst[b]
            rot = a.rotation_difference(c).to_matrix()
            along, axis = c.length / max(a.length, 1e-6), a.normalized()
        elif g not in UPRIGHT:
            p = old.data.bones[b].parent
            while p and p.name not in maps:
                p = p.parent
            if p:
                rot = maps[p.name][1]
        m = Matrix.Identity(3) * SIZE
        if axis:                                  # stretched along the bone only
            m += Matrix([[axis[i] * axis[j] * (along - SIZE) for j in range(3)] for i in range(3)])
        s, d = src[b], dst[b]
        if g.endswith('_ankle'):                  # soles on the ground
            m = Matrix.Diagonal((1, 1, d.z / max(src[b].z - floor, 1e-3) / SIZE)) @ m
        elif g.endswith('_ball'):                 # toes keep their place on the foot
            m, rot, s, d = (*maps[back[g[0] + '_ankle']][:2], *maps[back[g[0] + '_ankle']][2:])
            maps[b] = (m, rot, s, d)
            continue
        elif g.endswith('_clavicle'):             # the shoulder end counts, not the collar bone's root
            arm = back.get(g[0] + '_shoulder')
            if arm:
                rot, m, s, d = Matrix.Identity(3), Matrix.Identity(3) * SIZE, src[arm], dst[arm]
        maps[b] = (rot @ m, rot, s, d)
    # Bones outside the table follow their nearest listed parent
    follow = {}
    for n in names:
        q = old.data.bones.get(n)
        while q and q.name not in table:
            q = q.parent
        follow[n] = q.name if q else next(k for k, v in table.items() if v == 'pelvis')
    into = new.matrix_world.inverted()
    moved, weights = [], []
    for v in mesh.data.vertices:
        p, out, total, w = world @ v.co, Vector((0, 0, 0)), 0.0, {}
        for e in v.groups:
            if e.weight > 1e-4:
                b = follow[names[e.group]]
                m, _, s, d = maps[b]
                out += (d + m @ (p - s)) * e.weight
                total += e.weight
                w[table[b]] = w.get(table[b], 0) + e.weight
        if not total:
            stop(f'Vertex {v.index} of {mesh.name} has no bone weight.')
        moved.append(into @ (out / total))
        weights.append({k: x / total for k, x in w.items()})
    mesh.parent = None
    mesh.matrix_world = Matrix.Identity(4)
    if mesh.data.has_custom_normals:
        bpy.context.view_layer.objects.active = mesh
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    for v, co in zip(mesh.data.vertices, moved):
        v.co = co
    mesh.data.update()
    mesh.vertex_groups.clear()
    groups = {g: mesh.vertex_groups.new(name=g) for g in sorted(set(table.values()))}
    for i, w in enumerate(weights):
        for g, x in w.items():
            groups[g].add([i], x, 'REPLACE')
    for m in list(mesh.modifiers):
        mesh.modifiers.remove(m)
    mesh.modifiers.new('Armature', 'ARMATURE').object = new
    mesh.parent = new
    old.hide_set(True)
    for p in mesh.data.polygons:
        p.use_smooth = True
    zs = [(new.matrix_world @ c).z for c in moved]
    print(f'Fitted: {len(moved)} vertices, {max(zs) - min(zs):.2f} m tall, lowest point {min(zs):+.2f} m')


# ---- textures -------------------------------------------------------------------------------------------------------

NOTES = []          # what could not be kept, printed at the end


def note(text):
    if text not in NOTES:
        NOTES.append(text)


def usable(img):
    return bool(img) and img.size[0] > 0 and img.size[1] > 0 and len(img.pixels) > 0


def trace(socket, factor=(1, 1, 1), seen=None):
    """(image node or None, colour the image is multiplied with, plain colour or None) behind a material input."""
    seen = set() if seen is None else seen
    if not socket.is_linked:
        v = socket.default_value if hasattr(socket, 'default_value') else None
        return None, factor, tuple(v)[:3] if hasattr(v, '__len__') and len(v) >= 3 else None
    node = socket.links[0].from_node
    if node in seen:
        return None, factor, None
    seen.add(node)
    if node.type == 'TEX_IMAGE':
        return node, factor, None
    if node.type == 'RGB':
        return None, factor, tuple(node.outputs[0].default_value)[:3]
    if node.type == 'GROUP' and node.node_tree:
        out = next((n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT'), None)
        inner = out and out.inputs.get(socket.links[0].from_socket.name)
        if inner:
            found = trace(inner, factor, seen)
            if found[0]:
                return found
    inputs = [i for i in node.inputs if i.enabled and i.type in ('RGBA', 'VECTOR', 'SHADER')]
    if node.type in ('MIX', 'MIX_RGB') and getattr(node, 'blend_type', '') == 'MULTIPLY':
        for a, b in ((0, 1), (1, 0)):                     # (a tint: image times a colour)
            if len(inputs) > 1 and inputs[a].is_linked and not inputs[b].is_linked:
                tint = tuple(inputs[b].default_value)[:3]
                return trace(inputs[a], tuple(x * y for x, y in zip(factor, tint)), seen)
    plain_one = None
    for i in inputs:
        found = trace(i, factor, seen)
        if found[0]:
            return found
        plain_one = plain_one or (found[2] if i.is_linked else None)
    return None, factor, plain_one


class Look:
    """What a material shows: images, tint, plain colour, and where its UVs come from."""

    def __init__(self, mat):
        self.name = mat.name if mat else 'no material'
        self.color = self.normal = self.node = None
        self.tint, self.plain, self.alpha = (1, 1, 1), (.5, .5, .5), False
        tree = mat.node_tree if mat else None
        if not tree:
            self.plain = tuple(mat.diffuse_color)[:3] if mat else self.plain
            return
        shaders = [n for n in tree.nodes if n.type.startswith('BSDF') or n.type == 'EMISSION']
        shaders.sort(key=lambda n: n.type != 'BSDF_PRINCIPLED')
        for n in shaders:
            for name in ('Base Color', 'Color', 'Emission Color'):
                if name in n.inputs and not self.node:
                    node, tint, plain = trace(n.inputs[name])
                    if node and usable(node.image):
                        self.node, self.color, self.tint = node, node.image, tint
                    elif node:
                        note(f'{self.name}: the image {node.image.name if node.image else "(none)"} cannot be read. '
                             'File > External Data > Find Missing Files, then run the script again')
                    elif plain and name != 'Emission Color' and n is shaders[0]:
                        self.plain = tuple(a * b for a, b in zip(plain, tint))
            if 'Normal' in n.inputs and n.inputs['Normal'].is_linked and not self.normal:
                node = trace(n.inputs['Normal'])[0]
                self.normal = node.image if node and usable(node.image) else None
            self.alpha = self.alpha or 'Alpha' in n.inputs and n.inputs['Alpha'].is_linked
        if not self.node:                                 # another kind of shader: any image that is a colour
            for n in sorted(tree.nodes, key=lambda n: n != tree.nodes.active):
                if n.type == 'TEX_IMAGE' and usable(n.image) and n.image != self.normal and \
                        n.image.colorspace_settings.name != 'Non-Color':
                    self.node, self.color = n, n.image
                    note(f'{self.name}: unusual material, took its image {n.image.name}')
                    break
        self.key = (self.color, self.normal, tuple(round(x, 3) for x in self.tint), None if self.color else self.plain)

    def uvs(self, mesh):
        """The UV layer name and the 2D transform in front of the image."""
        layer, move = None, None
        node = self.node.inputs['Vector'].links[0].from_node if self.node and self.node.inputs['Vector'].is_linked else None
        if node and node.type == 'MAPPING':
            v = [node.inputs[k].default_value if k in node.inputs else d for k, d in
                 (('Location', (0, 0, 0)), ('Rotation', (0, 0, 0)), ('Scale', (1, 1, 1)))]
            c, d = math.cos(v[1][2]), math.sin(v[1][2])
            move = np.array([[c * v[2][0], -d * v[2][1], v[0][0]], [d * v[2][0], c * v[2][1], v[0][1]]])
            node = node.inputs['Vector'].links[0].from_node if node.inputs['Vector'].is_linked else None
        if node and node.type == 'UVMAP' and node.uv_map in mesh.data.uv_layers:
            layer = node.uv_map
        layers = mesh.data.uv_layers
        shown = next((l.name for l in layers if l.active_render), layers.active.name if layers.active else None)
        return layer or shown, move


def one_uv_map(mesh):
    """Every material's own UVs, with their transforms, in a single map called UVMap."""
    me = mesh.data
    if not me.uv_layers:
        note(f'{mesh.name} has no UVs: it gets a single point of its texture')
        me.uv_layers.new(name='UVMap')
        return
    out = np.empty(len(me.loops) * 2, 'f')
    me.uv_layers.active.data.foreach_get('uv', out)
    out, read = out.reshape(-1, 2), {}
    looks = [Look(s.material) for s in mesh.material_slots]
    index = np.empty(len(me.polygons), 'i')
    me.polygons.foreach_get('material_index', index)
    total = np.empty(len(me.polygons), 'i')
    me.polygons.foreach_get('loop_total', total)
    of_loop = np.repeat(index, total)
    for i, look in enumerate(looks):
        name, move = look.uvs(mesh)
        if name not in read:
            a = np.empty(len(me.loops) * 2, 'f')
            me.uv_layers[name].data.foreach_get('uv', a)
            read[name] = a.reshape(-1, 2)
        mine = of_loop == i
        uv = read[name][mine]
        out[mine] = uv if move is None else np.c_[uv, np.ones(len(uv))] @ move.T
    while me.uv_layers:
        me.uv_layers.remove(me.uv_layers[0])
    me.uv_layers.new(name='UVMap').data.foreach_set('uv', out.ravel())


def gather(active, old, game):
    """The character as one mesh: everything on its armature, and what else was selected."""
    chosen = [o for o in bpy.context.selected_objects if o.type == 'MESH' and o not in game]
    parts = [active] + [o for o in chosen if o != active]
    parts += [o for o in bpy.data.objects if o.type == 'MESH' and o not in parts and o not in game and
              o.find_armature() == old and o.visible_get() and len(o.data.polygons)]
    left = [o.name for o in bpy.data.objects if o.type == 'MESH' and o not in parts and o not in game and
            not o.find_armature() and o.visible_get() and o.name.split('.')[0] not in ('Icosphere', 'Cube', 'Plane')]
    if left:
        note('Not part of the character: ' + ', '.join(left) + ' (to keep one, select it too, before the main mesh)')
    for o in parts:
        o.data = o.data.copy() if o.data.users > 1 else o.data
        if o.data.shape_keys:                     # face shapes: the game cannot use them, and they block editing
            o.shape_key_clear()
        one_uv_map(o)
    def bare(o):
        """Vertices that follow no bone of the character."""
        real = {g.index for g in o.vertex_groups if g.name in old.data.bones}
        return [v.index for v in o.data.vertices if sum(e.weight for e in v.groups if e.group in real) < 1e-4]
    loose = {o: bare(o) for o in parts}
    body = max(parts, key=lambda o: len(o.data.vertices) - len(loose[o]))
    if len(loose[body]) == len(body.data.vertices):
        stop(f'{body.name} has no bone weights for the bones of {old.name}.')
    without, tree = set(loose[body]), KDTree(len(body.data.vertices) - len(loose[body]))
    for v in body.data.vertices:
        if v.index not in without:
            tree.insert(body.matrix_world @ v.co, v.index)
    tree.balance()
    for o in parts:
        for m in [m for m in o.modifiers if m.type != 'ARMATURE']:
            o.modifiers.remove(m)
        if not loose[o]:
            continue
        if len(loose[o]) == len(o.data.vertices) and o.parent_type == 'BONE' and o.parent_bone in old.data.bones:
            (o.vertex_groups.get(o.parent_bone) or o.vertex_groups.new(name=o.parent_bone)).add(loose[o], 1.0, 'REPLACE')
            continue
        for i in loose[o]:                        # (moves like the nearest place of the body)
            for g in o.data.vertices[i].groups:
                g.weight = 0
            source = body.data.vertices[tree.find(o.matrix_world @ o.data.vertices[i].co)[1]]
            for name, w in [(body.vertex_groups[e.group].name, e.weight) for e in source.groups]:
                (o.vertex_groups.get(name) or o.vertex_groups.new(name=name)).add([i], w, 'REPLACE')
        note(f'{o.name}: {len(loose[o])} vertices had no bone weights, they move with the nearest part of {body.name}')
    if len(parts) > 1:
        bpy.ops.object.select_all(action='DESELECT')
        for o in parts:
            o.select_set(True)
        bpy.context.view_layer.objects.active = active
        bpy.ops.object.join()
        print(f'Joined {len(parts)} meshes')
    return active


def stretch(a, w, h):
    """Another size, every pixel counted (and colours under transparent places kept, unlike Blender's own scaling)."""
    def weights(n, m):
        scale = n / m
        reach = max(scale, 1.0)
        at = (np.arange(m) + .5) * scale - .5
        t = np.clip(1 - np.abs(np.arange(n)[None] - at[:, None]) / reach, 0, None).astype('f')
        return t / t.sum(1, keepdims=True)
    if a.shape[0] != h:
        a = np.einsum('ij,jkc->ikc', weights(a.shape[0], h), a, optimize=True)
    if a.shape[1] != w:
        a = np.einsum('ij,kjc->kic', weights(a.shape[1], w), a, optimize=True)
    return a


def read_image(img):
    w, h = img.size
    a = np.empty(len(img.pixels), 'f')
    img.pixels.foreach_get(a)
    a = a.reshape(h, w, -1)
    if a.shape[2] < 3:
        a = np.repeat(a[..., :1], 3, 2)
    if a.shape[2] == 3:
        a = np.concatenate([a, np.ones((h, w, 1), 'f')], 2)
    if img.is_float:
        a = np.concatenate([to_srgb(a[..., :3]), a[..., 3:]], 2)
    return a


def to_srgb(x):
    x = np.clip(np.asarray(x, 'f'), 0, 1)
    return np.where(x < .0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - .055).astype('f')


def to_linear(x):
    return np.where(x < .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4).astype('f')


def inside(uv, starts, totals, faces, verts):
    """Moves UVs by whole tiles into the image. A texture repeats, so 1.3 and -1.7 show the same place as 0.3: many models
    are made that way. Returns how many tiles are still needed (a single face can reach over an edge)."""
    e = 0.004
    parent = {f: f for f in faces}

    def root(f):
        while parent[f] != f:
            parent[f] = parent[parent[f]]
            f = parent[f]
        return f
    seen = {}
    for f in faces:                               # faces that hang together in the UVs move together
        for l in range(starts[f], starts[f] + totals[f]):
            k = (verts[l], round(float(uv[l, 0]), 4), round(float(uv[l, 1]), 4))
            if k in seen:
                parent[root(f)] = root(seen[k])
            else:
                seen[k] = f
    islands = {}
    for f in faces:
        islands.setdefault(root(f), []).append(f)
    need = np.ones(2, int)
    for group in islands.values():
        ls = np.concatenate([np.arange(starts[f], starts[f] + totals[f]) for f in group])
        uv[ls] -= np.floor(uv[ls].min(0) + e)
        if (uv[ls].max(0) <= 1 + e).all():
            continue
        for f in group:
            ls = slice(starts[f], starts[f] + totals[f])
            uv[ls] -= np.floor(uv[ls].min(0) + e)
            need = np.maximum(need, np.ceil(uv[ls].max(0) - e).astype(int))
    return np.minimum(need, 8)


def split(cells, x, y, w, h, out):
    """Shares a rectangle out: cells = [(number, weight)], the bigger images get more room."""
    if len(cells) == 1:
        out[cells[0][0]] = (x, y, w, h)
        return
    total, half, best = sum(c[1] for c in cells), 0, None
    for i in range(1, len(cells)):
        half += cells[i - 1][1]
        if best is None or abs(half / total - .5) < abs(best[1] - .5):
            best = (i, half / total)
    i, part = best
    if w >= h:
        a = max(16, min(w - 16, round(w * part / 8) * 8))
        split(cells[:i], x, y, a, h, out)
        split(cells[i:], x + a, y, w - a, h, out)
    else:
        a = max(16, min(h - 16, round(h * part / 8) * 8))
        split(cells[:i], x, y, w, a, out)
        split(cells[i:], x, y + a, w, h - a, out)


def game_material(o):
    """{'color', 'normal', 'grey'}: the game's texture names of a game object, its colour image, and how bright it is."""
    mat = next((s.material for s in o.material_slots if s.material), None)
    if not mat:
        return None
    look = Look(mat)
    if not look.color:
        return None
    slots = mat.get('textures')
    slots = slots.to_dict() if hasattr(slots, 'to_dict') else dict(slots or {})
    pick = lambda *names: next((slots[n] for n in names if slots.get(n)), None)
    color = pick('Color1Map', 'g_tColorMap') or re.sub(r'(_with-alpha)?(\.\d+)?$', '', look.color.name)
    normal = pick('Normal1Map', 'g_tNormalMap') or (re.sub(r'_gl(\.\d+)?$', '', look.normal.name) if look.normal else None)
    return {'names': {'color': color, 'normal': normal, 'grey': pick('Mask4Map', 'Color4Map', 'g_tSpecMaskMap')},
            'named': bool(slots), 'size': tuple(look.color.size), 'bright': sum(look.tint) / 3, 'alpha': look.alpha}


def choose_target(game):
    """The game object whose material suits a whole character: a big texture, not darkened, not skin, hair or eyes."""
    if TARGET:
        o = next((o for o in game if o.name == TARGET), None)
        if not o or not game_material(o):
            stop(f'TARGET = {TARGET!r}: no such game object with a texture here.')
        return o, game_material(o)
    best = None
    for o in game:
        m = game_material(o)
        short = o.name.split('.')[1] if o.name.count('.') >= 2 else o.name
        if not m or m['alpha'] or re.search(r'head|arms?(?![a-z])|skin|hand|eye|hair|brow|lash|mouth|teeth|tongue', short):
            continue
        clothes = bool(re.search(r'shirt|torso|body|suit|pants|blouse|jacket|coat|legs|dress|cloth', short)) and 'metal' not in short
        score = (clothes, round(m['bright'] * math.sqrt(m['size'][0] * m['size'][1]) / 100), len(o.data.vertices))
        if best is None or score > best[0]:
            best = (score, o, m)
    if not best:
        stop('No game object with a suitable texture here. Write one into TARGET at the top of the script.')
    return best[1:]


def atlas(mesh, game):
    """All images and colours of the character in one image of the size the game uses."""
    target, info = choose_target(game)
    me = mesh.data
    looks = [Look(s.material) for s in mesh.material_slots] or [Look(None)]
    n_faces, n_loops = len(me.polygons), len(me.loops)
    starts, totals, index = (np.empty(n_faces, 'i') for _ in range(3))
    me.polygons.foreach_get('loop_start', starts)
    me.polygons.foreach_get('loop_total', totals)
    me.polygons.foreach_get('material_index', index)
    index = np.minimum(index, len(looks) - 1)
    verts = np.empty(n_loops, 'i')
    me.loops.foreach_get('vertex_index', verts)
    uv = np.empty(n_loops * 2, 'f')
    me.uv_layers['UVMap'].data.foreach_get('uv', uv)
    uv = uv.reshape(-1, 2)
    if not np.isfinite(uv).all():
        uv = np.nan_to_num(uv, nan=0, posinf=0, neginf=0)
    cells = {}                                    # look -> [faces, tiles]
    for i in np.unique(index):
        faces = np.nonzero(index == i)[0].tolist()
        look, need = looks[i], np.ones(2, int)
        if look.color or look.normal:
            if look.node and look.node.extension in ('EXTEND', 'CLIP'):
                uv[np.concatenate([np.arange(starts[f], starts[f] + totals[f]) for f in faces])] = np.clip(
                    uv[np.concatenate([np.arange(starts[f], starts[f] + totals[f]) for f in faces])], 0, 1)
            else:
                need = inside(uv, starts, totals, faces, verts)
        c = cells.setdefault(getattr(look, 'key', look.name), [look, [], need])
        c[1] += faces
        c[2] = np.maximum(c[2], need)
    cells = list(cells.values())
    W, H = info['size']
    k = max(1, 2048 // max(W, H))                 # (a small texture in the .glb: the game's may be larger)
    W, H = W * k, H * k

    area = np.empty(n_faces, 'f')
    me.polygons.foreach_get('area', area)

    def weight(look, faces, tiles):               # (by its own size, and more for what covers much of the body)
        img = look.color or look.normal
        share = max(float(area[faces].sum() / max(area.sum(), 1e-9)), 1e-3)
        return (img.size[0] * img.size[1] * int(tiles[0]) * int(tiles[1])) ** .75 * share ** .3 if img else 0
    sizes = [weight(*c) for c in cells]
    least = max(sum(sizes), 1) * .015
    order = sorted(((i, max(x, least)) for i, x in enumerate(sizes)), key=lambda c: -c[1])
    places = {}
    split(order, 0, 0, W, H, places)
    color, normal = np.full((H, W, 3), .5, 'f'), np.full((H, W, 3), (.5, .5, 1), 'f')
    gone = np.zeros(n_faces, bool)
    for i, (look, faces, tiles) in enumerate(cells):
        x, y, w, h = places[i]
        pad = min(6, w // 8, h // 8)
        iw, ih = w - 2 * pad, h - 2 * pad
        ls = np.concatenate([np.arange(starts[f], starts[f] + totals[f]) for f in faces])

        def sheet(img):
            a = read_image(img)
            a = stretch(a, max(1, iw // int(tiles[0])), max(1, ih // int(tiles[1])))
            a = np.tile(a, (int(tiles[1]), int(tiles[0]), 1))
            return a if a.shape[:2] == (ih, iw) else stretch(a, iw, ih)
        edge = ((pad, pad), (pad, pad), (0, 0))
        if look.color:
            a = sheet(look.color)
            if look.alpha and a[..., 3].min() < .1:
                # The body's material is solid. Faces that show nothing go; cut-out edges stay visible.
                px = np.clip((uv[ls] / tiles * (iw, ih)).astype(int), 0, (iw - 1, ih - 1))
                clear = a[px[:, 1], px[:, 0], 3] < .1
                at = 0
                for f in faces:
                    ps = px[at:at + totals[f]]
                    mid = np.clip(ps.mean(0).astype(int), 0, (iw - 1, ih - 1))
                    gone[f] = clear[at:at + totals[f]].all() and a[mid[1], mid[0], 3] < .1
                    at += totals[f]
                note(f'{look.name}: has see-through places. The game shows this object solid, so hair or lashes there get '
                     'visible edges')
            rgb = a[..., :3]
            if max(abs(t - 1) for t in look.tint) > .01:
                rgb = to_srgb(to_linear(rgb) * np.array(look.tint, 'f'))
            color[y:y + h, x:x + w] = np.pad(rgb, edge, 'edge')
        else:
            color[y:y + h, x:x + w] = to_srgb(look.plain)
        if look.normal:
            a = np.pad(sheet(look.normal)[..., :3], edge, 'edge')
            a[..., 1] = 1 - a[..., 1]             # Blender's green points up, the game's down
            normal[y:y + h, x:x + w] = a
        if look.color or look.normal:
            uv[ls] = np.clip(uv[ls] / tiles, 0, 1) * (iw / W, ih / H) + ((x + pad) / W, (y + pad) / H)
        else:
            uv[ls] = ((x + w / 2) / W, (y + h / 2) / H)
        print(f'  {look.name}: {look.color.name if look.color else "plain colour"} -> {w} x {h} pixels'
              + (f', {tiles[0]} x {tiles[1]} tiles' if max(tiles) > 1 else ''))
    me.uv_layers['UVMap'].data.foreach_set('uv', uv.ravel())
    label = re.sub(r'[^A-Za-z0-9_-]+', '-', mesh.name).strip('-') or 'character'
    folder = os.path.join(bpy.path.abspath(OUT_FOLDER), label)
    os.makedirs(folder, exist_ok=True)
    shown, saved = None, []
    for what, a in (('color', color), ('normal', normal), ('grey', np.full((64, 64, 3), ROUGH_GREY / 255, 'f'))):
        name = info['names'][what]
        if not name:
            continue
        h, w = a.shape[:2]
        img = bpy.data.images.new(name, w, h, alpha=False)
        img.colorspace_settings.name = 'sRGB' if what == 'color' else 'Non-Color'
        img.pixels.foreach_set(np.concatenate([a, np.ones((h, w, 1), 'f')], 2).ravel())
        img.filepath_raw = os.path.join(folder, name + '.png')
        img.file_format = 'PNG'
        img.save()
        saved.append(name + '.png')
        shown = shown or img
    if not info['names']['grey']:
        note('Shine stays as it is on the game\'s material, which has no picture for it' if info['named'] else
             'Shine stays the game\'s: this game model was saved with an older version. Save it again in the app for all names')
    # One material showing the sheet, so the view is what the game will use
    mat = bpy.data.materials.new(f'new_character {label}')
    if not mat.node_tree:
        mat.use_nodes = True
    node = mat.node_tree.nodes.new('ShaderNodeTexImage')
    node.image = shown
    bsdf = next(x for x in mat.node_tree.nodes if x.type == 'BSDF_PRINCIPLED')
    mat.node_tree.links.new(node.outputs['Color'], bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.8
    me.polygons.foreach_set('material_index', np.zeros(n_faces, 'i'))
    me.materials.clear()
    me.materials.append(mat)
    if gone.any():
        me.polygons.foreach_set('select', gone)
        bpy.context.view_layer.objects.active = mesh
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_mode(type='FACE')
        bpy.ops.object.mode_set(mode='OBJECT')
        me.polygons.foreach_set('select', gone)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.delete(type='FACE')
        bpy.ops.object.mode_set(mode='OBJECT')
        print(f'  {int(gone.sum())} invisible faces removed')
    me.update()
    same = [o.name for o in game if (game_material(o) or {}).get('names', {}).get('color') == info['names']['color']]
    print(f'Textures saved to {folder}: ' + ', '.join(saved))
    out = [f'Now join the character into  {target.name}  (its texture is replaced).']
    if len(same) > 1:
        out.append('These share that texture, so delete them: ' + ', '.join(x for x in same if x != target.name))
    return out


def show(lines):
    """In the console, in a text called 'fit_character result', and in a small window."""
    print('\n>>> ' + '\n    '.join(lines))
    text = bpy.data.texts.get('fit_character result') or bpy.data.texts.new('fit_character result')
    text.from_string('\n'.join(lines))
    if bpy.app.background:
        return
    short = [w for x in lines for w in re.findall(r'.{1,110}(?:\s|$)', x)]

    def draw(self, _context):
        for x in short:
            self.layout.label(text=x)
    bpy.context.window_manager.popup_menu(draw, title='Character fitted', icon='CHECKMARK')


def find_character(rigs):
    """(main mesh, its armature): the selected mesh with the most vertices on a skeleton. The order of the clicks and how
    the mesh is tied to its armature do not matter."""
    chosen = [o for o in {*bpy.context.selected_objects, bpy.context.view_layer.objects.active} if o]
    old_rigs = [o for o in bpy.data.objects if o.type == 'ARMATURE' and o not in rigs]
    for o in list(chosen):                        # (the armature itself was clicked: its meshes are meant)
        if o in old_rigs:
            chosen += [m for m in bpy.data.objects if m.type == 'MESH' and m.find_armature() == o and m not in chosen]
    meshes = [o for o in chosen if o.type == 'MESH' and o.find_armature() not in rigs]
    if not meshes:
        if any(o.type == 'MESH' for o in chosen):
            stop('This is a character of the game, and there is no second one in the scene. To put it onto another one\'s skeleton,\n'
                 'import that one too (saved with the app). Otherwise select the new character\'s mesh; to fit one again, import it again.')
        stop('Select the new character\'s mesh first.')

    def matching(o, rig):                         # vertex groups named like bones
        return sum(g.name in rig.data.bones for g in o.vertex_groups)
    found = []
    for o in meshes:
        rig = o.find_armature()
        if not rig or not matching(o, rig):
            rig = max(old_rigs, key=lambda r: matching(o, r), default=None)
            rig = rig if rig and matching(o, rig) else None
        if rig:
            found.append((len(o.data.vertices), o.name, o, rig))
    if found:
        return max(found)[2:]
    names = ', '.join(o.name for o in meshes)
    if not old_rigs:
        stop(f'The skeleton of the new character is not in this file any more (selected: {names}). Import the character again.')
    if any(o.vertex_groups for o in meshes):
        stop(f'The bone weights of {names} belong to none of the skeletons here ({", ".join(r.name for r in old_rigs)}).\n'
             'Import the character again.')
    stop(f'{names}: no bone weights. Select the character\'s main mesh too (the one that moves with the skeleton).')


# ---- a character of the game onto the skeleton of another one ----------------------------------------------------------
TORSO = {'pelvis', 'spinea', 'spineb', 'spinec', 'spined', 'neck', 'l_clavicle', 'r_clavicle'}
JOINTS = TORSO | {'headb'} | {f'{g}_{n}' for g in 'lr' for n in ('shoulder', 'elbow', 'wrist', 'upper_leg', 'knee', 'ankle', 'ball', *(
    f + i for f in ('thumb', 'index', 'middle', 'ring', 'pinky') for i in 'abc'))}


def body_shape(np, src, dst):
    """How a body goes onto other joints and keeps its shape. src, dst: {joint: position}.
    ({joint: 3x4 matrix} of head, arms, hands and legs, warp): what hangs on the joints of the torso takes warp(points), which
    gives the new points and their 3x3 derivatives. The spine itself is not matched joint by joint, only hips, shoulders, neck
    and head: every skeleton puts the joints between them somewhere else."""
    both = [n for n in src if n in dst]
    ends = [n for n in ('l_upper_leg', 'r_upper_leg', 'l_shoulder', 'r_shoulder', 'neck', 'headb') if n in both]
    if len(ends) == 6:
        front = np.cross(src['l_shoulder'] - src['r_shoulder'], src['neck'] - (src['l_upper_leg'] + src['r_upper_leg']) / 2)
        front *= 0.1 / np.linalg.norm(front)               # (10 cm before and behind each joint: the body keeps its depth)
        depth = -front, front
        A = np.array([src[n] + d for n in ends for d in depth])
        B = np.array([dst[n] + d for n in ends for d in depth])
        k, T = len(A), np.concatenate([np.ones((len(A), 1)), A], 1)
        S = np.block([[np.linalg.norm(A[:, None] - A[None], axis=2), T], [T.T, np.zeros((4, 4))]])
        C = np.linalg.solve(S, np.concatenate([B - A, np.zeros((4, 3))]))

        def warp(P):
            D = P[:, None] - A[None]
            r = np.linalg.norm(D, axis=2)
            U = D / np.maximum(r, 1e-9)[:, :, None]
            return (P + r @ C[:k] + C[k] + P @ C[k + 1:],
                    np.eye(3) + np.einsum('kj,nkl->njl', C[:k], U) + C[k + 1:].T)
    else:
        go = dst['pelvis'] - src['pelvis'] if 'pelvis' in both else np.zeros(3)

        def warp(P):
            return P + go, np.repeat(np.eye(3)[None], len(P), 0)
    out = {}

    def pin(n, shape):
        out[n] = np.concatenate([shape, (dst[n] - shape @ src[n])[:, None]], 1)

    def limb(n, to, turn, girth=1.0):
        """Turned (starting from `turn`) and stretched so that it ends at the next joint; (turn, stretch)."""
        if to not in both:
            pin(n, turn * girth)
            return turn, girth
        a, b = src[to] - src[n], dst[to] - dst[n]
        la, lb = np.linalg.norm(a), np.linalg.norm(b)
        if min(la, lb) < 1e-4:
            pin(n, turn * girth)
            return turn, girth
        a, b = a / la, b / lb
        c = turn @ a
        v = np.cross(c, b)
        x = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
        turn = (np.eye(3) + x + x @ x / max(1 + float(c @ b), 1e-3)) @ turn
        long = min(max(lb / la, 0.5), 1.6)
        pin(n, turn @ (girth * np.eye(3) + (long - girth) * np.outer(a, a)))
        return turn, long
    if 'headb' in both:
        pin('headb', np.eye(3))
    for g in ('l_', 'r_'):
        turn = np.eye(3)
        for n, to in (('upper_leg', 'knee'), ('knee', 'ankle')):
            if g + n in both:
                turn, _ = limb(g + n, g + to, turn)
        for n in ('ankle', 'ball'):
            if g + n in both:
                pin(g + n, np.eye(3))
        turn = np.eye(3)
        for n, to in (('shoulder', 'elbow'), ('elbow', 'wrist')):
            if g + n in both:
                turn, _ = limb(g + n, g + to, turn)
        w = g + 'wrist'
        if w not in both:
            continue
        # The palm in one piece, as well as it fits the knuckles; then each finger from there
        far = {n: np.linalg.norm(src[n] - src[w]) for n in both if n.startswith(g)}
        inner = far.get(g + 'pinkya', 1) < 0.75 * far.get(g + 'ringa', 0)       # (that joint is in the palm on many hands)
        knuckles = [n for n in (g + 'indexa', g + 'middlea', g + 'ringa', g + ('pinkyb' if inner else 'pinkya')) if n in both]
        size = 1.0
        if len(knuckles) > 2:
            X, Y = np.array([src[n] - src[w] for n in knuckles]), np.array([dst[n] - dst[w] for n in knuckles])
            U, _, V = np.linalg.svd(Y.T @ X)
            turn = U @ np.diag([1, 1, np.sign(np.linalg.det(U @ V))]) @ V
            size = float(min(max(np.sqrt((Y ** 2).sum() / (X ** 2).sum()), 0.75), 1.3))
        pin(w, turn * size)
        for f in ('thumb', 'index', 'middle', 'ring', 'pinky'):
            t, longs = turn, []
            for i, j in ('ab', 'bc'):
                n = g + f + i
                if n not in both:
                    continue
                if f == 'pinky' and i == 'a' and inner:
                    out[n] = out[w]
                    continue
                t, long = limb(n, g + f + j, t, size)
                longs.append(long)
            n = g + f + 'c'
            if n in both and longs:
                a = src[n] - src[g + f + 'b']
                a = a / max(np.linalg.norm(a), 1e-9)
                pin(n, t @ (size * np.eye(3) + (sum(longs) / len(longs) - size) * np.outer(a, a)))
    return out, warp


def place(np, P, N, J, W, moves):
    """Points and normals moved with their joints J (weights W). moves: (matrices, which joints take the warp of the torso,
    what is added before that, the warp)."""
    matrices, torso, before, warp = moves
    M = (matrices[J] * (W * ~torso[J])[:, :, None, None]).sum(1)
    out, L = np.einsum('nij,nj->ni', M[:, :, :3], P) + M[:, :, 3], M[:, :, :3].copy()
    for s in np.unique(before[torso], axis=0):
        w = (W * (torso & (before == s).all(1))[J]).sum(1)
        on = w > 0
        if on.any():
            Q, D = warp(P[on] + s)
            out[on] += w[on, None] * Q
            L[on] += w[on, None, None] * D
    turned = np.stack([np.cross(L[:, 1], L[:, 2]), np.cross(L[:, 2], L[:, 0]), np.cross(L[:, 0], L[:, 1])], 1)
    normals = np.einsum('nij,nj->ni', turned, N)
    return out, normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-9)


def bone_moves(old, new):
    """(what `place` needs to know, [(bone of old, the bone of new that takes over)]), in world space."""
    bones = list(old.data.bones)
    here = {b.name: i for i, b in enumerate(bones)}
    names = [re.sub(r'\.\d+$', '', b.name) for b in bones]
    src = {n: np.array(old.matrix_world @ b.head_local) for n, b in reversed(list(zip(names, bones)))}
    dst = {b.name: np.array(new.matrix_world @ b.head_local) for b in new.data.bones}
    first = {n: i for i, n in reversed(list(enumerate(names)))}
    limbs, warp = body_shape(np, {n: p for n, p in src.items() if n in JOINTS}, {n: p for n, p in dst.items() if n in JOINTS})
    # Moving hair and clothes: the game shows them where the body's joints are (headb_hair_cloth_fma: headb)
    shifts, twin = {}, {}
    for n in names:
        body = next((n[:k] for k in range(len(n), 0, -1) if n[k:k + 1] == '_' and n[:k] in src), None) if 'cloth' in n else None
        if body and body != 'root':
            shifts.setdefault(n[len(body) + 1:], {})[body] = src[body] - src[n]
            twin[n] = first[body]
    shifts = {k: v.get('headb', np.median(np.array(list(v.values())), axis=0)) for k, v in shifts.items()}
    main_joints = [n for n in JOINTS if n in src and n in dst]
    moves, takes = [None] * len(bones), [None] * len(bones)

    def solve(i):
        if moves[i] is not None:
            return
        n, up = names[i], here[bones[i].parent.name] if bones[i].parent else -1
        up = twin.get(n, up)
        if up >= 0 and 'cloth' in n and n not in dst and names[up] == 'pelvis' and n not in twin:       # (a free joint of cloth)
            up = first['headb' if 'hair' in n else min(main_joints, key=lambda k: np.linalg.norm(src[k] - src[n]))]
        if up >= 0:
            solve(up)
        takes[i] = n if n in dst else takes[up] if up >= 0 else 'pelvis'
        moves[i] = limbs[n] if n in limbs else 'torso' if n in TORSO or up < 0 else moves[up]
    for i in range(len(bones)):
        solve(i)
    torso = np.array([isinstance(m, str) for m in moves])
    matrices, before = np.array([np.eye(4)[:3] if t else m for m, t in zip(moves, torso)]), np.zeros((len(bones), 3))
    for i, n in enumerate(names):
        shift = next((v for k, v in shifts.items() if n.endswith('_' + k)), None)
        if shift is not None and np.abs(shift).max() > 2e-3:
            before[i] = shift
            matrices[i, :, 3] += matrices[i, :, :3] @ shift
    return (matrices, torso, before, warp), {b.name: (i, takes[i]) for i, b in enumerate(bones)}


def onto_other_rig(old, new):
    """Every mesh of the game character `old` onto the armature `new`. Returns the meshes."""
    moves, bones = bone_moves(old, new)
    meshes = [o for o in bpy.data.objects if o.type == 'MESH' and o.find_armature() == old]
    for o in meshes:
        if o.data.users > 1:
            o.data = o.data.copy()
        world, me = np.array(o.matrix_world), o.data
        n = len(me.vertices)
        groups = [bones.get(g.name) for g in o.vertex_groups]
        total, on, weights = np.zeros(n), [], {}
        for v in me.vertices:
            mine = [(groups[e.group], e.weight) for e in v.groups if e.group < len(groups) and groups[e.group] and e.weight > 0]
            on.append(mine)
            total[v.index] = sum(w for _, w in mine)
            for (_, name), w in mine:
                of = weights.setdefault(name, {})
                of[v.index] = of.get(v.index, 0.0) + w
        bare = total < 1e-6
        J, W = np.zeros((n, max(map(len, on), default=0) or 1), int), np.zeros((n, max(map(len, on), default=0) or 1))
        for i, mine in enumerate(on):
            for k, ((bone, _), w) in enumerate(mine):
                J[i, k], W[i, k] = bone, w / max(total[i], 1e-9)
        corners, at, co = np.zeros(len(me.loops) * 3, 'f'), np.zeros(len(me.loops), np.int32), np.zeros(n * 3, 'f')
        me.corner_normals.foreach_get('vector', corners)
        me.loops.foreach_get('vertex_index', at)
        if me.shape_keys:
            o.shape_key_clear()
        me.vertices.foreach_get('co', co)
        P = co.reshape(-1, 3) @ world[:3, :3].T + world[:3, 3]
        N = corners.reshape(-1, 3) @ np.linalg.inv(world[:3, :3])
        new_co, _ = place(np, P, np.zeros_like(P), J, W, moves)
        _, normals = place(np, P[at], N, J[at], W[at], moves)
        new_co[bare], normals[bare[at]] = P[bare], N[bare[at]]
        me.vertices.foreach_set('co', new_co.astype('f').ravel())
        o.parent = None
        o.matrix_world = Matrix.Identity(4)
        me.update()
        me.normals_split_custom_set([tuple(x) for x in normals.tolist()])
        o.vertex_groups.clear()
        for name, of in weights.items():
            group = o.vertex_groups.new(name=name)
            for i, w in of.items():
                group.add([i], min(w / total[i], 1.0), 'REPLACE')
        for m in [m for m in o.modifiers if m.type == 'ARMATURE']:
            o.modifiers.remove(m)
        o.modifiers.new('Armature', 'ARMATURE').object = new
        o.parent = new
        o.matrix_parent_inverse = new.matrix_world.inverted()
        if bare.any():
            note(f'{o.name}: {int(bare.sum())} vertices without bone weights stayed where they were')
    kept = [o for o in bpy.data.objects if o.parent == old]
    if not kept:
        bpy.data.objects.remove(old)
    return meshes


def game_character(rigs):
    """(its armature, the other one) when what is selected is a character of the game and there is another one, else None."""
    chosen = [o for o in {*bpy.context.selected_objects, bpy.context.view_layer.objects.active} if o]
    if any(o.type == 'MESH' and o.find_armature() not in rigs for o in chosen):
        return None                    # (a new character, or a loose part of one)
    mine = {o if o.type == 'ARMATURE' else o.find_armature() for o in chosen if o.type in ('MESH', 'ARMATURE')} & set(rigs)
    if not mine or len(rigs) < 2:
        return None
    if len(mine) > 1:
        stop('Parts of two game characters are selected. Select only the one that should move onto the other\'s skeleton\n'
             '(one of its meshes is enough).')
    others = [r for r in rigs if r not in mine]
    if len(others) > 1:
        stop('There are more than two game skeletons here: ' + ', '.join(r.name for r in rigs) + '.\nDelete the ones you do not need.')
    return mine.pop(), others[0]


def main():
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    rigs = [o for o in bpy.data.objects if o.type == 'ARMATURE' and 'l_upper_leg' in o.data.bones and 'headb' in o.data.bones]
    pair = game_character(rigs)
    if pair:
        NOTES.clear()
        names = pair[0].name, pair[1].name
        meshes = onto_other_rig(*pair)
        bpy.context.view_layer.update()
        show([f'{names[0]}: its {len(meshes)} parts are on {names[1]} now, with the bones of that skeleton.',
              '1. Delete what you do not want of either character. Keep the object names.',
              '2. Export > glTF 2.0: format glTF Binary, Data > Mesh > Attributes ticked, nothing under Limit to.',
              '3. In the app: File > Use a .glb instead of..., and choose who gets replaced.'] + ['! ' + n for n in NOTES])
        return
    if not bpy.data.filepath:
        stop('Save the .blend file first (Ctrl+S): the textures are written next to it.')
    if not rigs:
        stop('No game rig here: import the .glb saved by the app (or ucmt export-mesh).')
    mesh, old = find_character(rigs)
    print(f'Character: {mesh.name}, skeleton: {old.name}')
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    game = [o for o in bpy.data.objects if o.type == 'MESH' and o.find_armature() in rigs]
    NOTES.clear()
    mesh = gather(mesh, old, game)
    fit(mesh, old, rigs[0])
    show(atlas(mesh, game) + ['! ' + n for n in NOTES])


main()
