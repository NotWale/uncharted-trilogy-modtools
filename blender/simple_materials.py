# SPDX-License-Identifier: GPL-2.0-or-later
"""Gives materials with complicated nodes (DAZ, skin and hair shaders) a plain Principled BSDF: colour, transparency and
normal map. That is what a .glb can hold (Blender 4.2 or newer; Scripting tab > Open > Run).

Select the meshes first. Nothing is deleted: the old nodes stay, only the output changes. To go back, click the old Material
Output node in the Shading tab (or Ctrl+Z). What was found is printed, and is in the text `simple_materials result`.
"""
import re
import bpy

ALL = False          # True: also materials that are a plain Principled BSDF already
COLOR = {'base color', 'bc', 'color', 'diffuse', 'diffuse color', 'albedo'}
ALPHA = {'alpha', 'opacity', 'transparency'}
SHADER_ENDS = ('GROUP', 'OUTPUT_MATERIAL')
ADDONS = re.compile(r'goldenpalace|dicktator|genital', re.I)     # (anatomical add-ons are left alone)


def ends(tex):
    """[(node, socket, went through a normal map node, through a bump node)] an image arrives at, also behind mix nodes."""
    out, seen, todo = [], set(), [(tex, False, False)]
    while todo:
        node, normal, bump = todo.pop()
        for socket in node.outputs:
            for link in socket.links:
                to = link.to_node
                if to.type in SHADER_ENDS or to.type.startswith('BSDF'):
                    # (a group that only turns a normal map around is not the end yet)
                    if to.type == 'GROUP' and not any(s.type == 'SHADER' for s in to.outputs) and to.name not in seen:
                        seen.add(to.name)
                        todo.append((to, normal, bump))
                    out.append((to, link.to_socket.name.strip().lower(), normal, bump))
                elif to.name not in seen:
                    seen.add(to.name)
                    todo.append((to, normal or to.type == 'NORMAL_MAP', bump or to.type == 'BUMP'))
    return out


def surface(tree):
    out = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
    return out, out.inputs['Surface'].links[0].from_node if out and out.inputs['Surface'].is_linked else None


def pictures(tree):
    """The image nodes for (colour, normal map, transparency), None where there is none."""
    best = {'color': (0, None), 'normal': (0, None), 'alpha': (0, None)}
    for t in tree.nodes:
        if t.type != 'TEX_IMAGE' or not t.image or t.mute or not t.image.size[0]:
            continue
        name, size = t.image.name.lower() + ' ' + t.label.lower(), min(t.image.size[0], 4096)
        data = t.image.colorspace_settings.name.lower() in ('non-color', 'raw')
        for node, socket, normal, bump in ends(t):
            transparent = node.type == 'GROUP' and node.node_tree and 'transparent' in node.node_tree.name.lower()
            if socket in COLOR and not data and not re.search(r'sss|translu|scatter', name):
                kind, value = 'color', size
            elif socket in ALPHA or transparent and socket == 'fac':
                kind, value = 'alpha', size
            elif socket == 'normal' and data and (normal or not bump) and not re.search(r'pores|detail|bump|sweat', name):
                kind, value = 'normal', size * (2 if normal else 1)
            else:
                continue
            if value > best[kind][0]:
                best[kind] = (value, t)
    return best['color'][1], best['normal'][1], best['alpha'][1]


def simplify(mat):
    tree = mat.node_tree
    old, shader = surface(tree)
    if any(t.type == 'TEX_IMAGE' and t.image and ADDONS.search(t.image.name) for t in tree.nodes):
        return 'left alone (anatomical add-on)'
    if shader and shader.type == 'BSDF_PRINCIPLED' and not ALL:
        return 'fine already'
    color, normal, alpha = pictures(tree)
    if not color:
        return '! no colour picture found' + ('' if any(t.type == 'TEX_IMAGE' for t in tree.nodes) else
                                              ' (a clear layer, like the wet film on eyes: delete those faces)')
    at = old.location if old else (0, 0)
    new = tree.nodes.new('ShaderNodeBsdfPrincipled')
    new.location = at[0] + 300, at[1]
    new.inputs['Roughness'].default_value = 0.6
    tree.links.new(color.outputs['Color'], new.inputs['Base Color'])
    if alpha:
        tree.links.new(alpha.outputs['Alpha' if alpha == color else 'Color'], new.inputs['Alpha'])
    if normal:
        turn = tree.nodes.new('ShaderNodeNormalMap')
        turn.location = at[0] + 100, at[1] - 400
        tree.links.new(normal.outputs['Color'], turn.inputs['Color'])
        tree.links.new(turn.outputs['Normal'], new.inputs['Normal'])
    out = tree.nodes.new('ShaderNodeOutputMaterial')
    out.location = at[0] + 600, at[1]
    tree.links.new(new.outputs['BSDF'], out.inputs['Surface'])
    for n in tree.nodes:
        if n.type == 'OUTPUT_MATERIAL':
            n.is_active_output = n == out
    return 'changed: ' + ', '.join(f'{k} {t.image.name}' for k, t in (('colour', color), ('normal', normal), ('transparency', alpha)) if t)


def main():
    meshes = [o for o in bpy.context.selected_objects if o.type == 'MESH']
    if not meshes:
        raise RuntimeError('\n\n>>> Select the meshes first (Object Mode, click them in the 3D view or the Outliner).\n')
    mats = dict.fromkeys(s.material for o in meshes for s in o.material_slots if s.material and s.material.node_tree)
    lines = [f'{m.name}: {simplify(m)}' for m in mats]
    lines.sort(key=lambda x: (': !' not in x, ': fine' in x))
    text = bpy.data.texts.get('simple_materials result') or bpy.data.texts.new('simple_materials result')
    text.clear()
    text.write('\n'.join(lines))
    print('\n'.join(lines))
    count = sum(': changed' in x for x in lines)

    def draw(self, _):
        for x in [x for x in lines if ': fine' not in x][:25]:
            self.layout.label(text=x[:150])
    if not bpy.app.background:
        bpy.context.window_manager.popup_menu(draw, title=f'{count} materials changed', icon='MATERIAL')


main()
