# SPDX-License-Identifier: GPL-2.0-or-later
"""Gives a new mesh the bone weights of the game character it stands on. Its shape is not changed.
(Blender 4.2 or newer; Scripting tab > Open > Run)

1. Import the game character (.glb from the app) and put the new mesh over it: same size, same pose.
2. Select the new mesh (several are fine). It takes the weights of the character's skin and clothes.
   To take them only from certain parts, Shift+click those game meshes too (the hair for new hair, for example).
3. Run. Old weights of the new mesh are replaced, and it is attached to the character's armature.

This is better than Armature Deform > With Automatic Weights: the game's skeleton has many helper bones (thigh, knee, shoulder...)
that Blender takes for normal ones. Vertices that found no matching place on the character get the weights of their
neighbours; they are selected in Edit Mode afterwards, so you see where the new mesh does not fit the character.
"""
import re
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

REACH = 0.08        # how far away the character's surface may be, as a share of 1.7 m of height
ANGLE = 60          # and how much it may be turned (this keeps the left leg from taking the right leg's weights)
SMOOTH = 4          # rounds of smoothing afterwards
MOST = 4            # bones per vertex (what the .glb export keeps)
NOT_BODY = re.compile(r'hair|lash|eye|teeth|tongue|mouth|brow|badge|metal|necklace|watch|ring|holster|gun|shadow', re.I)
GAME_NAME = re.compile(r'^[\w-]+\.[^.]+\.\d+(\.\d{3})?$')


def stop(text):
    raise RuntimeError('\n\n>>> ' + text + '\n')


def world(ob):
    """Points and normals of a mesh in world space."""
    me, m = ob.data, np.array(ob.matrix_world)
    co, no = np.empty(len(me.vertices) * 3), np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get('co', co)
    me.vertices.foreach_get('normal', no)
    no = no.reshape(-1, 3) @ np.linalg.inv(m[:3, :3])
    return co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3], no / np.maximum(np.linalg.norm(no, axis=1, keepdims=True), 1e-9)


def character(meshes, rig):
    """One surface of these game meshes: points, triangles, normals of them, weights, names of the bones."""
    names = [b.name for b in rig.data.bones]
    number = {n: i for i, n in enumerate(names)}
    points, tris, weights, first = [], [], [], 0
    for o in meshes:
        P, _ = world(o)
        W = np.zeros((len(P), len(names)), 'f')
        to = [number.get(g.name) for g in o.vertex_groups]
        for v in o.data.vertices:
            for g in v.groups:
                if g.group < len(to) and to[g.group] is not None:
                    W[v.index, to[g.group]] = g.weight
        o.data.calc_loop_triangles()
        T = np.empty(len(o.data.loop_triangles) * 3, int)
        o.data.loop_triangles.foreach_get('vertices', T)
        points.append(P)
        weights.append(W)
        tris.append(T.reshape(-1, 3) + first)
        first += len(P)
    P, T, W = np.concatenate(points), np.concatenate(tris), np.concatenate(weights)
    N = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    size = np.linalg.norm(N, axis=1)
    keep = (size > 1e-12) & (W[T].sum(2) > 0.01).all(1)
    return P, T[keep], N[keep] / size[keep, None], W / np.maximum(W.sum(1, keepdims=True), 1e-9), names


def pieces(count, edges):
    """Number of the connected piece of every vertex."""
    label = np.arange(count)
    while len(edges):
        low = np.minimum(label[edges[:, 0]], label[edges[:, 1]])
        new = label.copy()
        np.minimum.at(new, edges[:, 0], low)
        np.minimum.at(new, edges[:, 1], low)
        new = new[new]
        if (new == label).all():
            break
        label = new
    return label


def copy_weights(ob, rig, body):
    P, T, N, W, names = body
    X, normals = world(ob)
    count = len(X)
    scale = max(np.ptp(P[:, 2]), 0.5) / 1.7
    reach, turned = REACH * scale, np.cos(np.radians(ANGLE))
    tree = BVHTree.FromPolygons([Vector(p) for p in P.tolist()], T.tolist())

    def at(point, face):               # the weights at the nearest point of a triangle
        a, b, c = P[T[face]]
        m = np.array([b - a, c - a]).T
        u, v = np.linalg.lstsq(m, np.array(point) - a, rcond=None)[0]
        u, v = max(u, 0.0), max(v, 0.0)
        if u + v > 1:
            u, v = u / (u + v), v / (u + v)
        return (1 - u - v) * W[T[face, 0]] + u * W[T[face, 1]] + v * W[T[face, 2]]
    out, known = np.zeros((count, len(names)), 'f'), np.zeros(count, bool)
    for i in range(count):
        best = None
        point, _, face, far = tree.find_nearest(Vector(X[i]))
        if far is None:
            continue
        if far <= reach and N[face] @ normals[i] >= turned:
            best = point, face
        elif far <= reach:
            for q, _, f, d in sorted(tree.find_nearest_range(Vector(X[i]), min(reach, far * 2 + 0.02 * scale)), key=lambda x: x[3]):
                if N[f] @ normals[i] >= turned:
                    best = q, f
                    break
        if best:
            out[i], known[i] = at(*best), True
    used = np.flatnonzero(out[known].sum(0) > 0) if known.any() else np.zeros(0, int)
    E = np.empty(len(ob.data.edges) * 2, int)
    ob.data.edges.foreach_get('vertices', E)
    E = E.reshape(-1, 2)
    # (vertices in the same place, where the file is split along UV seams, belong together)
    _, first, same = np.unique(np.round(X / (1e-5 * scale)).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    same = first[same.reshape(-1)]
    E = np.unique(np.sort(same[E], axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    piece = pieces(count, E)[same]
    lost = [p for p in np.unique(piece) if not known[piece == p].any()]
    for p in lost:                     # (a piece on its own that lies nowhere near: the nearest place, however it is turned)
        for i in np.flatnonzero(piece == p):
            point, _, face, _ = tree.find_nearest(Vector(X[i]))
            out[i] = at(point, face)
    if lost:
        used = np.flatnonzero(out.sum(0) > 0)
    found = known.copy()
    known = known | np.isin(piece, lost)
    A = out[:, used].astype('f')
    # The rest is filled in from its neighbours, from the edge of the known area inwards
    degree = np.bincount(E.ravel(), minlength=count).astype('f')

    def around(values):
        total = np.zeros_like(values)
        np.add.at(total, E[:, 0], values[E[:, 1]])
        np.add.at(total, E[:, 1], values[E[:, 0]])
        return total
    known = known[same] | known
    A[~known] = 0
    ready, empty = known.copy(), ~known
    while True:
        n = around(ready.astype('f')[:, None])[:, 0]
        new = ~ready & (n > 0) & (degree > 0)
        if not new.any():
            break
        A[new] = (around(A * ready[:, None])[new]) / n[new, None]
        ready |= new
    area = np.flatnonzero(degree > 0)
    for k in range(60 if empty.any() else 0):
        A[empty & (degree > 0)] = (around(A) / np.maximum(degree, 1)[:, None])[empty & (degree > 0)]
    for k in range(SMOOTH):
        A[area] = 0.5 * A[area] + 0.5 * (around(A) / np.maximum(degree, 1)[:, None])[area]
    A = A[same]
    # Small separate things (buttons, buckles) stay stiff
    label, numbers = np.unique(piece, return_inverse=True)
    if len(label) > 1:
        for p in range(len(label)):
            mine = numbers == p
            if np.ptp(X[mine], axis=0).max() < 0.05 * scale:
                A[mine] = A[mine].mean(0)
    if A.shape[1] > MOST:
        A[A < np.sort(A, axis=1)[:, -MOST][:, None]] = 0
    A[A < 0.01] = 0
    A /= np.maximum(A.sum(1, keepdims=True), 1e-9)
    # onto the mesh
    ob.vertex_groups.clear()
    for k, bone in enumerate(used):
        rows = np.flatnonzero(A[:, k] > 0)
        if len(rows):
            group = ob.vertex_groups.new(name=names[bone])
            for i in rows.tolist():
                group.add([i], float(A[i, k]), 'REPLACE')
    for m in [m for m in ob.modifiers if m.type == 'ARMATURE']:
        ob.modifiers.remove(m)
    place = ob.matrix_world.copy()
    ob.parent, ob.parent_type = rig, 'OBJECT'
    ob.matrix_world = place
    ob.modifiers.new('Armature', 'ARMATURE').object = rig
    me = ob.data
    me.polygons.foreach_set('select', np.zeros(len(me.polygons), bool))
    me.edges.foreach_set('select', np.zeros(len(me.edges), bool))
    me.vertices.foreach_set('select', ~found)
    me.update()
    return int((~found).sum()), count


def main():
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    rigs = [o for o in bpy.data.objects if o.type == 'ARMATURE' and 'l_upper_leg' in o.data.bones and 'headb' in o.data.bones]
    if not rigs:
        stop('No game character in the scene. Import one that was saved with the app first.')

    def of_game(o):
        return o.find_armature() in rigs and bool(GAME_NAME.match(o.name)) and len(o.vertex_groups) > 50
    chosen = [o for o in bpy.context.selected_objects if o.type == 'MESH']
    new, wanted = [o for o in chosen if not of_game(o)], [o for o in chosen if of_game(o)]
    if not new:
        stop('Select the new mesh. (Parts of the game character can be selected with it: then only those give their weights.)')
    rig = wanted[0].find_armature() if wanted else rigs[0]
    if not wanted and len(rigs) > 1:
        stop('There are several game skeletons: ' + ', '.join(r.name for r in rigs) + '. Shift+click the game meshes to copy from as well.')
    if any(o.find_armature() != rig for o in wanted):
        stop('The selected game meshes belong to different skeletons.')
    if rig.data.pose_position == 'POSE' and any((b.matrix_basis.to_translation().length > 1e-4 or b.matrix_basis.to_quaternion().angle > 1e-3)
                                                for b in rig.pose.bones):
        stop('The character is posed. Pose Mode, A, Alt+R, Alt+G, then run this again.')
    source = wanted or [o for o in bpy.data.objects if o.type == 'MESH' and of_game(o) and o.find_armature() == rig and
                        o not in new and not NOT_BODY.search(o.name.split('.')[1])]
    if not source:
        stop('The character has no body or clothes left to copy from. Import it again (it can be deleted afterwards).')
    body = character(source, rig)
    lines = ['Weights from: ' + ', '.join(o.name for o in source)]
    for o in new:
        if o.data.users > 1:
            o.data = o.data.copy()
        missing, count = copy_weights(o, rig, body)
        lines.append(f'{o.name}: {count} vertices, {100 * missing / count:.0f}% without a matching place on the character' +
                     (' (selected in Edit Mode)' if missing else ''))
        if missing > count * 0.25:
            lines.append('! That is a lot: is the new mesh in the same place, size and pose as the character?')
    lines.append('Test it: select the armature, Pose Mode, turn an arm and a leg.')
    print('\n'.join(lines))
    if not bpy.app.background:
        bpy.context.window_manager.popup_menu(lambda self, _: [self.layout.label(text=x[:160]) for x in lines], title='Weights copied', icon='CHECKMARK')


main()
