#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""ucmt - Uncharted: The Nathan Drake Collection modding tool (inspect actor paks, export and replace textures, export models).

Works on the PS4 game data (u3data/build/main/...). Pure Python 3.8+; Pillow is optional (PNG output).
Runs the same on Windows and Linux.

  python3 ucmt.py list <actor.pak>
  python3 ucmt.py export-tex <actor.pak> [-o DIR] [--name SUBSTRING] [--png] [--resident]
  python3 ucmt.py export-mesh <actor.pak> [--with <actor.pak>] [-o out.glb] [--lod N|all]     (Blender: File > Import > glTF)
  python3 ucmt.py make-mod <mod dir> --pak <actor.pak> <edited.png|edited.glb>...
  python3 ucmt.py pack --game <game dir> -o <file.ucmod> <mod dir>...     (then BB_MOD_PATCHES=<file.ucmod>)
  python3 ucmt.py mount --game <game dir> --out <overlay dir> <mod dir>...  (for builds without BB_MOD_PATCHES)

Textures: an actor pak holds only small resident mips (up to 64x64). The full-resolution mips are streamed from
texturedict*/ps4/<dictionary>-tstrm*.pak, found through TextureDictionaries.csv; export-tex uses those when present
(--resident keeps to the pak's own copy).
"""
import argparse
import csv
import glob
import io
import json
import shutil
import os
import re
import struct
import sys

PAK_MAGIC = 0xA79  # low 16 bits; actor paks 0x00000A79, texture dictionaries 0x00010A79
ITEM_MAGIC = 0x12345

# DXGI formats seen in the game (the pak stores DXGI_FORMAT values directly).
DXGI = {
    71: ('BC1_UNORM', 8), 72: ('BC1_UNORM_SRGB', 8),
    74: ('BC2_UNORM', 16), 75: ('BC2_UNORM_SRGB', 16),
    77: ('BC3_UNORM', 16), 78: ('BC3_UNORM_SRGB', 16),
    80: ('BC4_UNORM', 8), 81: ('BC4_SNORM', 8),
    83: ('BC5_UNORM', 16), 84: ('BC5_SNORM', 16),
    95: ('BC6H_UF16', 16), 96: ('BC6H_SF16', 16),
    98: ('BC7_UNORM', 16), 99: ('BC7_UNORM_SRGB', 16),
}
DXGI_UNCOMPRESSED = {  # format: (name, bytes per pixel)
    28: ('R8G8B8A8_UNORM', 4), 29: ('R8G8B8A8_UNORM_SRGB', 4),
    87: ('B8G8R8A8_UNORM', 4), 91: ('B8G8R8A8_UNORM_SRGB', 4),
    61: ('R8_UNORM', 1), 49: ('R8G8_UNORM', 2), 10: ('R16G16B16A16_FLOAT', 8),
}


def u16(b, o): return struct.unpack_from('<H', b, o)[0]
def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def u64(b, o): return struct.unpack_from('<Q', b, o)[0]


class Pak:
    """A Naughty Dog pak: header, pointer fix-up table, pages of resource items, then a raw data block."""

    def __init__(self, path, index_only=False):
        self.path = path
        with open(path, 'rb') as f:
            head = f.read(0x40)
            if len(head) < 0x24 or (u32(head, 0) & 0xFFFF) != PAK_MAGIC:
                raise ValueError(f'{path}: not a Naughty Dog pak (magic {u32(head, 0):#x})')
            self.version = u32(head, 0)
            self.header_size = u32(head, 4)
            page_count, page_table = u32(head, 0x10), u32(head, 0x14)
            self.data_size = u32(head, 0x20)
            f.seek(0)
            hdr = f.read(self.header_size)
            self.pages = [(u32(hdr, page_table + i * 12), u32(hdr, page_table + i * 12 + 4)) for i in range(page_count)]
            # Fix-ups: (source page, 0, target page, 0, u32 offset): which qwords are pointers and to which page.
            fix = u32(hdr, 0x1C)
            count, first = u32(hdr, fix + 8), u32(hdr, fix + 4)
            self.fixups = {}
            self.fixup_at = {}   # the same keys -> file offset of the entry
            for i in range(count):
                e = first + i * 8
                if e + 8 > len(hdr):
                    break
                self.fixups[(hdr[e], u32(hdr, e + 4))] = hdr[e + 2]
                self.fixup_at[(hdr[e], u32(hdr, e + 4))] = e
            self.page_table = page_table
            self.page_data = []
            for off, size in self.pages:
                f.seek(off)
                self.page_data.append(f.read(size))
            last = self.pages[-1]
            self.data_start = last[0] + last[1]  # the raw data block follows the last page directly
        self.items = []  # (page, offset of item in page, type, name)
        for pi, page in enumerate(self.page_data):
            for e in range(u16(page, 0x12)):
                eo = 0x14 + e * 16
                if u32(page, eo + 12) != ITEM_MAGIC:
                    break
                io = u32(page, eo + 8)
                self.items.append((pi, io, self.cstr(pi, u64(page, io + 8)), self.cstr(pi, u64(page, eo))))

    def cstr(self, page, off):
        b = self.page_data[page]
        end = b.find(b'\0', off)
        return b[off:end if end >= 0 else len(b)].decode('latin1')

    def ptr(self, page, off):
        """The pointer stored at (page, off): (target page, offset in it), or None when it is not a pointer."""
        target = self.fixups.get((page, off))
        if target is None:
            return None
        return target, u64(self.page_data[page], off)

    def items_of(self, kind):
        return [(p, o, n) for p, o, t, n in self.items if t == kind]

    def read_data(self, off, size):
        with open(self.path, 'rb') as f:
            f.seek(self.data_start + off)
            return f.read(size)


class Texture:
    def __init__(self, pak, page, item_off):
        b = pak.page_data[page]
        d = item_off + 0x20  # item header: name ptr, type ptr, size, 0x12345, 8 bytes
        self.pak = pak
        self.data_off = u64(b, d + 0x08)
        self.size = u32(b, d + 0x10)
        self.hash32 = u32(b, d + 0x14)
        self.fmt = u32(b, d + 0x1C)
        self.flags = u32(b, d + 0x20)       # byte 3: faces (6 = cube map), byte 2: 0x0f on sRGB colour
        self.mips = u32(b, d + 0x24)
        self.width = u32(b, d + 0x28)
        self.height = u32(b, d + 0x2C)
        self.depth_or_slices = u32(b, d + 0x30)
        self.source = pak.cstr(page, u64(b, d + 0x38))  # d:/dev/.../texture2/<art path>/<HASH>.ndb
        self.faces = (self.flags >> 24) or 1  # flags byte 3

    @property
    def key(self):
        """The cooked path with its hash and without .ndb: the TextureDictionaries.csv 'path'."""
        s = self.source
        return s[:-4] if s.endswith('.ndb') else s

    @property
    def art_path(self):
        s = self.key
        if '/texture2/' in s:
            s = s.split('/texture2/', 1)[1]
        return s.rsplit('/', 1)[0]

    @property
    def fmt_name(self):
        return (DXGI.get(self.fmt) or DXGI_UNCOMPRESSED.get(self.fmt) or (f'DXGI {self.fmt}',))[0]

    def read(self):
        return self.pak.read_data(self.data_off, self.size)


# ---- PS4 (GCN) tiling ----------------------------------------------------------------------------------------
# Texture mips are stored in 1D-thin micro tiles: 8x8 elements (4x4-pixel blocks for BC formats) per tile, the
# elements inside a tile in Morton order (x0 y0 x1 y1 x2 y2), tiles row by row, each mip padded to whole tiles.
# Checked against the byte sizes (1024x1024 BC1, 11 mips = 701440 bytes).

_MORTON = [0] * 64
for _y in range(8):
    for _x in range(8):
        _MORTON[_y * 8 + _x] = ((_x & 1) | ((_y & 1) << 1) | ((_x & 2) << 1) | ((_y & 2) << 2) |
                                ((_x & 4) << 2) | ((_y & 4) << 3))


def element_layout(tex):
    if tex.fmt in DXGI:
        return 4, DXGI[tex.fmt][1]           # block size in pixels, bytes per element
    if tex.fmt in DXGI_UNCOMPRESSED:
        return 1, DXGI_UNCOMPRESSED[tex.fmt][1]
    raise ValueError(f'unsupported format {tex.fmt}')


def mip_dims(tex, level):
    return max(1, tex.width >> level), max(1, tex.height >> level)


def detile_mip(src, pos, w, h, block, bpe):
    """Returns (linear bytes, tiled size consumed)."""
    ew, eh = (w + block - 1) // block, (h + block - 1) // block
    pw, ph = (ew + 7) & ~7, (eh + 7) & ~7
    tiled_size = pw * ph * bpe
    out = bytearray(ew * eh * bpe)
    tiles_x = pw // 8
    tile_bytes = 64 * bpe
    for y in range(eh):
        ty, iy = divmod(y, 8)
        row = ty * tiles_x
        for x in range(ew):
            tx, ix = divmod(x, 8)
            s = pos + (row + tx) * tile_bytes + _MORTON[iy * 8 + ix] * bpe
            o = (y * ew + x) * bpe
            out[o:o + bpe] = src[s:s + bpe]
    return bytes(out), tiled_size


def detile(tex, raw):
    """All mips (and faces) of a texture as linear data in DDS order, and the number of mips decoded."""
    block, bpe = element_layout(tex)
    faces = []
    pos = 0
    for _face in range(tex.faces):
        mips = []
        for level in range(tex.mips):
            w, h = mip_dims(tex, level)
            ew, eh = (w + block - 1) // block, (h + block - 1) // block
            need = ((ew + 7) & ~7) * ((eh + 7) & ~7) * bpe
            if pos + need > len(raw):
                break
            data, used = detile_mip(raw, pos, w, h, block, bpe)
            mips.append(data)
            pos += used
        faces.append(mips)
    levels = min(len(m) for m in faces)
    return b''.join(b''.join(m[:levels]) for m in faces), levels


def dds_bytes(tex, linear, levels):
    """A DDS file with a DX10 header (the DXGI format stored as is)."""
    block, bpe = element_layout(tex)
    ew = (tex.width + block - 1) // block
    pitch_or_linear = ew * bpe * (((tex.height + block - 1) // block) if block > 1 else 1)
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | (0x80000 if block > 1 else 0x8)
    caps = 0x1000 | (0x400008 if levels > 1 else 0) | (0x8 if tex.faces == 6 else 0)
    caps2 = 0xFE00 if tex.faces == 6 else 0
    header = struct.pack('<4sIIIIIII44x', b'DDS ', 124, flags, tex.height, tex.width,
                         pitch_or_linear if block > 1 else ew * bpe, 0, levels)
    header += struct.pack('<II4sIIIII', 32, 0x4, b'DX10', 0, 0, 0, 0, 0)  # pixel format: FourCC DX10
    header += struct.pack('<IIIII', caps, caps2, 0, 0, 0)
    header += struct.pack('<IIIII', tex.fmt, 3, 0x4 if tex.faces == 6 else 0, 1, 0)  # DX10: 2D texture
    return header + linear


# ---- texture dictionaries (streamed full-resolution mips) ----------------------------------------------------

class Streams:
    def __init__(self, actor_pak_path):
        self.dirs = []
        p = os.path.abspath(actor_pak_path).replace('\\', '/')
        if '/build/main/' in p:
            main = p.split('/build/main/', 1)[0] + '/build/main'
            self.dirs = sorted(glob.glob(os.path.join(main, 'texturedict*', 'ps4')))
        self.where = {}   # key -> dictionary name
        for d in self.dirs:
            c = os.path.join(d, 'TextureDictionaries.csv')
            if os.path.isfile(c):
                with open(c, newline='', encoding='latin1') as f:
                    for row in csv.reader(f, skipinitialspace=True):
                        if len(row) > 2 and row[0] != 'dictionary':
                            self.where[row[1].strip()] = (d, row[0].strip())
        self._index = {}  # (dir, dictionary) -> {key: (file, Texture)}

    def index(self, d, name):
        k = (d, name)
        if k not in self._index:
            found = {}
            for fn in sorted(glob.glob(os.path.join(d, name + '-tstrm*.pak'))):
                pak = Pak(fn)
                for page, off, _ in pak.items_of('VRAM_DESC'):
                    t = Texture(pak, page, off)
                    found[t.key] = t
            self._index[k] = found
        return self._index[k]

    def find(self, tex):
        hit = self.where.get(tex.key)
        if not hit:
            return None, None
        d, name = hit
        return self.index(d, name).get(tex.key), name



# ---- encoding (import) -----------------------------------------------------------------------------------------
# Needs numpy and Pillow (pip install numpy pillow). BC1 and BC3 (colours, with alpha), BC4 (one channel), BC5 (normal maps).

def tile_mip(linear, w, h, block, bpe):
    """Inverse of detile_mip: linear elements -> one mip in 1D-thin tiles, padded to whole tiles."""
    np, _ = _np()
    ew, eh = (w + block - 1) // block, (h + block - 1) // block
    pw, ph = (ew + 7) & ~7, (eh + 7) & ~7
    full = np.zeros((ph, pw, bpe), np.uint8)
    full[:eh, :ew] = np.frombuffer(linear, np.uint8, ew * eh * bpe).reshape(eh, ew, bpe)
    cells = full.reshape(ph // 8, 8, pw // 8, 8, bpe).transpose(0, 2, 1, 3, 4).reshape(ph // 8, pw // 8, 64, bpe)
    out = np.zeros_like(cells)
    out[:, :, np.array(_MORTON)] = cells
    return out.tobytes()


def _np():
    try:
        import numpy
        from PIL import Image
        return numpy, Image
    except ImportError:
        sys.exit('Importing textures needs numpy and Pillow: pip install numpy pillow')


def encode_bc1(rgb):
    """BC1 of an image, in bands (a 4096x4096 one would need gigabytes at once)."""
    return b''.join(_encode_bc1(rgb[y:y + 256]) for y in range(0, rgb.shape[0], 256))


def _bc4_blocks(a):
    """One channel as BC4 blocks (u64): each 4x4 block with 8 steps between its smallest and largest value."""
    np, _ = _np()
    h, w = a.shape
    bh, bw = (h + 3) // 4, (w + 3) // 4
    a = np.pad(a, ((0, bh * 4 - h), (0, bw * 4 - w)), mode='edge')
    px = a.reshape(bh, 4, bw, 4).transpose(0, 2, 1, 3).reshape(-1, 16).astype(np.float32)
    hi, lo = px.max(1), px.min(1)
    span = np.maximum(hi - lo, 1)[:, None]
    step = np.round((hi[:, None] - px) / span * 7).astype(np.int64)     # 0 = hi ... 7 = lo
    code = np.array([0, 2, 3, 4, 5, 6, 7, 1], np.uint64)[step]
    code[hi == lo] = 0
    bits = (code << (3 * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64)
    return hi.astype(np.uint64) | (lo.astype(np.uint64) << np.uint64(8)) | (bits << np.uint64(16))


def encode_bc4(rgb):
    return b''.join(_bc4_blocks(rgb[y:y + 512, :, 0]).astype('<u8').tobytes() for y in range(0, rgb.shape[0], 512))


def encode_bc5(rgb):
    np, _ = _np()
    return b''.join(np.stack([_bc4_blocks(rgb[y:y + 512, :, c]) for c in (0, 1)], 1).astype('<u8').tobytes()
                    for y in range(0, rgb.shape[0], 512))


def encode_bc3(rgba):
    """Alpha as BC4, then the colours as BC1."""
    np, _ = _np()
    return b''.join(np.stack([_bc4_blocks(rgba[y:y + 256, :, 3]).astype('<u8'),
                              np.frombuffer(_encode_bc1(rgba[y:y + 256, :, :3]), '<u8')], 1).tobytes()
                    for y in range(0, rgba.shape[0], 256))


def _encode_bc1(rgb):
    """rgb: uint8 array (H, W, 3) -> BC1 blocks (opaque 4-colour mode), row by row. PCA endpoints, then two
    least-squares refinements."""
    np, _ = _np()
    h, w = rgb.shape[:2]
    bh, bw = (h + 3) // 4, (w + 3) // 4
    a = np.pad(rgb, ((0, bh * 4 - h), (0, bw * 4 - w), (0, 0)), mode='edge').astype(np.float32)
    px = a.reshape(bh, 4, bw, 4, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 16, 3)
    n = px.shape[0]
    mean = px.mean(1)
    cen = px - mean[:, None]
    cov = np.einsum('nki,nkj->nij', cen, cen)
    axis = np.ones((n, 3), np.float32)
    for _ in range(8):
        axis = np.einsum('nij,nj->ni', cov, axis)
        axis /= np.maximum(np.linalg.norm(axis, axis=1, keepdims=True), 1e-9)
    t = np.einsum('nki,ni->nk', cen, axis)
    e0 = np.clip(mean + axis * t.max(1, keepdims=True), 0, 255)
    e1 = np.clip(mean + axis * t.min(1, keepdims=True), 0, 255)
    weights = np.array([1.0, 0.0, 2 / 3, 1 / 3], np.float32)

    def quant(e):
        q = np.round(e * np.array([31, 63, 31]) / 255).astype(np.int32)
        return np.clip(q, 0, [31, 63, 31])

    def expand(q):
        return np.stack([(q[:, 0] << 3) | (q[:, 0] >> 2), (q[:, 1] << 2) | (q[:, 1] >> 4),
                         (q[:, 2] << 3) | (q[:, 2] >> 2)], 1).astype(np.float32)

    def assign(q0, q1):
        c0, c1 = expand(q0), expand(q1)
        pal = np.stack([c0, c1, (2 * c0 + c1) / 3, (c0 + 2 * c1) / 3], 1)          # (n, 4, 3)
        dist = ((px[:, :, None, :] - pal[:, None, :, :]) ** 2).sum(-1)           # (n, 16, 4)
        return dist.argmin(-1), dist.min(-1).sum(1)

    q0, q1 = quant(e0), quant(e1)
    idx, err = assign(q0, q1)
    for _ in range(2):  # least squares: px ~ w*e0 + (1-w)*e1 for the chosen indices
        wa = weights[idx]
        wb = 1 - wa
        aa, bb, ab = (wa * wa).sum(1), (wb * wb).sum(1), (wa * wb).sum(1)
        xa, xb = (wa[..., None] * px).sum(1), (wb[..., None] * px).sum(1)
        det = aa * bb - ab * ab
        ok = np.abs(det) > 1e-6
        safe = np.where(ok, det, 1)
        n0 = np.clip((xa * bb[:, None] - xb * ab[:, None]) / safe[:, None], 0, 255)
        n1 = np.clip((xb * aa[:, None] - xa * ab[:, None]) / safe[:, None], 0, 255)
        r0, r1 = quant(n0), quant(n1)
        ridx, rerr = assign(r0, r1)
        better = ok & (rerr < err)
        q0[better], q1[better], idx[better], err[better] = r0[better], r1[better], ridx[better], rerr[better]
    c0 = (q0[:, 0] << 11) | (q0[:, 1] << 5) | q0[:, 2]
    c1 = (q1[:, 0] << 11) | (q1[:, 1] << 5) | q1[:, 2]
    swap = c0 < c1   # 4-colour mode needs c0 > c1: swap the end points and the indices 0<->1, 2<->3
    c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
    idx = np.where(swap[:, None], idx ^ 1, idx)
    idx = np.where((c0 == c1)[:, None], 0, idx)
    bits = (idx.astype(np.uint32) << (2 * np.arange(16, dtype=np.uint32))).sum(1).astype(np.uint32)
    out = np.zeros((n, 2), np.uint32)
    out[:, 0] = c0.astype(np.uint32) | (c1.astype(np.uint32) << 16)
    out[:, 1] = bits
    return out.astype('<u4').tobytes()


def encode_chain(image_path, desc):
    """All mips of the full texture `desc`, encoded (linear, per level), from an image of the same size."""
    np, Image = _np()
    encode = {71: encode_bc1, 72: encode_bc1, 77: encode_bc3, 78: encode_bc3, 80: encode_bc4, 83: encode_bc5}.get(desc.fmt)
    if not encode:
        raise ValueError(f'importing {desc.fmt_name} is not supported yet (only BC1, BC3, BC4 and BC5)')
    im = Image.open(image_path).convert('RGBA' if encode is encode_bc3 else 'RGB')
    if im.size != (desc.width, desc.height):
        print(f'  {os.path.basename(image_path)}: {im.size[0]}x{im.size[1]} resized to the game\'s {desc.width}x{desc.height}')
        im = im.resize((desc.width, desc.height), Image.LANCZOS)
    levels = []
    cur = im
    for level in range(desc.mips):
        w, h = mip_dims(desc, level)
        if cur.size != (w, h):
            cur = cur.resize((w, h), Image.BOX)
        levels.append(encode(np.asarray(cur)))
    return levels


def tiled_levels(desc, levels, first):
    """Tiled bytes for `desc` from the encoded chain, starting at chain level `first`."""
    block, bpe = element_layout(desc)
    out = b''
    for level in range(desc.mips):
        w, h = mip_dims(desc, level)
        out += tile_mip(levels[first + level], w, h, block, bpe)
    if len(out) != desc.size:
        raise ValueError(f'tiled size {len(out)} != {desc.size} for {desc.art_path}')
    return out


# ---- mods ------------------------------------------------------------------------------------------------------
# A mod is a folder: mod.json + the edited images. `mount` builds an overlay of the game folder: links to every
# original file, real patched copies for the files the mod changes. The game is then started on the overlay.

DATA_DIRS = ('u1data', 'u2data', 'u3data')


def game_root_of(path):
    p = os.path.abspath(path)
    parts = p.replace('\\', '/').split('/')
    for i, part in enumerate(parts):
        if part in DATA_DIRS:
            return os.sep.join(parts[:i]) or os.sep, '/'.join(parts[i:])
    raise ValueError(f'{path}: not inside u1data/u2data/u3data of a game folder')


def cmd_make_mod(args):
    folder, base = os.path.dirname(os.path.abspath(args.pak)), os.path.splitext(os.path.basename(args.pak))[0]
    # Textures are looked up in the model, the --with ones, then its variants (hero-london-dirt-01, ...).
    sources = [args.pak] + args.with_pak + [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                                            if f.startswith(base + '-') and f.endswith('.pak')]
    texs = {}
    if any(not i.lower().endswith('.glb') or '=' in i for i in args.images):
        for path in sources:
            pak = Pak(path)
            rel = game_root_of(path)[1]
            for p, o, _ in pak.items_of('VRAM_DESC'):
                t = Texture(pak, p, o)
                texs.setdefault(safe_name(t.art_path), {}).setdefault(t.key, (t, []))[1].append(rel)
    os.makedirs(os.path.join(args.mod, 'textures'), exist_ok=True)
    manifest_path = os.path.join(args.mod, 'mod.json')
    manifest = {'format': 1, 'name': os.path.basename(os.path.abspath(args.mod)), 'textures': []}
    if os.path.isfile(manifest_path):
        with open(manifest_path, encoding='utf-8') as f:
            manifest = json.load(f)
    for img in args.images:
        if img.lower().endswith('.glb'):
            add_model_to_mod(img, args, manifest)
            continue
        stem = os.path.splitext(os.path.basename(img))[0]
        if '=' in img and not os.path.exists(img):         # <game texture>=<any file>
            stem, img = img.split('=', 1)
        if stem not in texs:
            sys.exit(f'{img}: no texture named {stem} in {base} or its variants (names as export-tex writes them)')
        t, rels = next(iter(texs[stem].values()))
        dest = os.path.join('textures', stem + os.path.splitext(img)[1].lower())
        if os.path.abspath(img) != os.path.abspath(os.path.join(args.mod, dest)):
            shutil.copyfile(img, os.path.join(args.mod, dest))
        manifest['textures'] = [e for e in manifest['textures'] if e['key'] != t.key]
        manifest['textures'].append({'key': t.key, 'image': dest.replace(os.sep, '/'), 'pak': rels[0], 'paks': rels})
        print(f'  {stem}: {t.art_path} (in ' + ', '.join(r.rsplit('/', 1)[-1][:-4] for r in rels) + ')')
    textures_for_variants(args, folder, manifest)
    with open(manifest_path, 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2)
    print(f'Mod: {os.path.abspath(args.mod)} ({len(manifest["textures"])} textures, {len(manifest.get("meshes", []))} models)')


def textures_for_variants(args, folder, manifest):
    """A rebuilt object has new UVs, and the dirty versions of the outfit get it too: their own textures would not fit it,
    so they get the new image as well (unless the mod has one for them)."""
    np, _ = _np()
    images = {e['key']: e for e in manifest['textures']}

    def plain_key(path):
        return path[:-4] if path.endswith('.ndb') else path
    for entry in manifest.get('meshes', []):
        if len(entry['paks']) < 2:
            continue
        paks = [Pak(os.path.join(folder, r.rsplit('/', 1)[-1])) for r in entry['paks']]
        with np.load(os.path.join(args.mod, *entry['data'].split('/'))) as z:
            rebuilt = {int(k.split('_')[0]) for k in z.files if k.endswith('_v_tris')}
        slots = []
        for pak in paks:
            mats = read_materials(pak)
            slots.append({m.index: dict(mats.get(m.material, {'textures': []})['textures'])
                          for m in read_submeshes(pak) if m.index in rebuilt})
        for pak, rel, mine in zip(paks[1:], entry['paks'][1:], slots[1:]):
            here = {}
            for p, o, _ in pak.items_of('VRAM_DESC'):
                t = Texture(pak, p, o)
                here[t.key] = t
            for i in rebuilt:
                for slot, path in slots[0][i].items():
                    source, key = images.get(plain_key(path)), plain_key(mine[i].get(slot, ''))
                    if source and key in here and key not in images:
                        images[key] = {**source, 'key': key, 'pak': rel, 'paks': [rel]}
                        manifest['textures'].append(images[key])
                        print(f'  {safe_name(here[key].art_path)}: the same image (for {os.path.basename(pak.path)[:-4]})')


def _is_link(path):
    if os.path.islink(path):
        return True
    isj = getattr(os.path, 'isjunction', None)
    return bool(isj and isj(path))


def _make_link(link, target):
    is_dir = os.path.isdir(target)
    if os.name == 'nt':                # junctions and hard links: they need no special right, and look like the real thing
        try:
            if is_dir:
                import _winapi
                _winapi.CreateJunction(target, link)
            else:
                os.link(target, link)
            return
        except OSError:
            pass
    try:  # relative: the overlay keeps working when the folder holding game and overlay moves
        rel = os.path.relpath(target, os.path.dirname(link))
    except ValueError:  # another drive (Windows)
        rel = target
    try:
        os.symlink(rel, link, target_is_directory=is_dir)
    except OSError as e:
        where = os.path.dirname(link)
        if os.name != 'nt':
            sys.exit(f'{where}: no links can be made here ({e.strerror}). Choose a folder on a normal Linux drive (ext4, btrfs, ...).')
        sys.exit(f'{where}: no links to the game can be made here. Choose a folder on the same drive as the game; the drive must '
                 'use NTFS (not exFAT or FAT32).')


def _remove_overlay(path):
    """Removes an overlay without ever following a link into the game folder."""
    for entry in list(os.scandir(path)):
        _remove_entry(entry.path)


def _remove_entry(full):
    if _is_link(full):
        os.rmdir(full) if (os.name == 'nt' and os.path.isdir(full)) else os.unlink(full)
    elif os.path.isdir(full):
        _remove_overlay(full)
        os.rmdir(full)
    else:
        os.unlink(full)


def plan_writes(game, mods):
    """Two dicts by file (relative to the game folder, os.sep): [(offset, bytes)] written over it, and [(offset, bytes)]
    inserted into it (offsets in the original file)."""
    # Plan: {relative file: [(absolute offset, bytes)]}
    writes, growers = {}, {}
    streams_cache = {}
    for mod in mods:
        with open(os.path.join(mod, 'mod.json'), encoding='utf-8') as f:
            manifest = json.load(f)
        print(f'Mod {manifest.get("name", mod)}:')
        for e in manifest.get('meshes', []):
            plan_mesh_writes(game, mod, e, writes, growers)
        for e in manifest.get('textures', []):
            levels = None
            for rel_pak in e.get('paks', [e['pak']]):
                pak_path = os.path.join(game, *rel_pak.split('/'))
                pak = Pak(pak_path)
                resident = next((t for t in (Texture(pak, p, o) for p, o, _ in pak.items_of('VRAM_DESC'))
                                 if t.key == e['key']), None)
                if resident is None:
                    print(f'  ! {e["key"]} not in {rel_pak}: skipped'); continue
                if levels is None:
                    st = streams_cache.setdefault(os.path.dirname(pak_path), Streams(pak_path))
                    full, dname = st.find(resident)
                    desc = full or resident
                    levels = encode_chain(os.path.join(mod, e['image']), desc)
                    if full:
                        rel = os.path.relpath(full.pak.path, game)
                        writes.setdefault(rel, []).append((full.pak.data_start + full.data_off, tiled_levels(full, levels, 0)))
                first = next(i for i in range(desc.mips) if mip_dims(desc, i) == (resident.width, resident.height))
                writes.setdefault(os.path.relpath(pak_path, game), []).append(
                    (pak.data_start + resident.data_off, tiled_levels(resident, levels, first)))
            if levels is None:
                continue
            print(f'  {resident.art_path}: {desc.width}x{desc.height}' + (f' -> {dname} dictionary + ' if full else ' -> ')
                  + e['pak'].rsplit('/', 1)[-1])
    inserts = {}
    for rel, g in growers.items():
        w, inserts[rel] = g.finish()
        writes[rel] += w
    return writes, inserts



def cmd_pack(args):
    """One .ucmod (BB_MOD_PATCHES): every byte range the mods change, with the CRC-32 of the original bytes."""
    import zlib
    game = os.path.abspath(args.game)
    if not os.path.isfile(os.path.join(game, 'eboot.bin')):
        sys.exit(f'{game}: no eboot.bin (the game folder)')
    writes, inserts = plan_writes(game, args.mods)
    # Version 2 only when a file grows: version 1 also runs on the first builds with BB_MOD_PATCHES.
    version = 2 if inserts else 1
    blob = bytearray(b'UCMOD\0\0' + bytes([version]) + struct.pack('<I', len(writes)))
    total = added = 0
    for rel, patches in sorted(writes.items()):
        path = os.path.join(game, rel)
        name = rel.replace(os.sep, '/').encode()
        blob += struct.pack('<H', len(name)) + name + struct.pack('<QI', os.path.getsize(path), len(patches))
        with open(path, 'rb') as f:
            for off, data in patches:
                f.seek(off)
                orig = f.read(len(data))
                blob += struct.pack('<QII', off, len(data), zlib.crc32(orig)) + data
                total += len(data)
        if version == 2:
            blob += struct.pack('<I', len(inserts.get(rel, [])))
            for off, data in inserts.get(rel, []):
                blob += struct.pack('<QI', off, len(data)) + data
                added += len(data)
    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, 'wb') as f:
        f.write(blob)
    print(f'{out}: {len(writes)} files, {total / 1024:.0f} KiB of patched bytes' + (f', {added / 1024:.0f} KiB added' if added else ''))
    print(f'Play with it: BB_MOD_PATCHES="{os.path.abspath(out)}" ./play.sh u3   '
          f'(several: separated by ;)')

def read_ucmod(path, with_data=False):
    """{file: {'size', 'ranges': [(offset, length, data or None)], 'crcs': [CRC-32 of the original bytes], 'inserts': [...]}};
    ValueError when damaged."""
    out = {}
    with open(path, 'rb') as f:
        end = os.fstat(f.fileno()).st_size

        def take(n):
            b = f.read(n)
            if len(b) != n:
                raise ValueError('the file is cut off')
            return b
        head = take(12)
        if head[:7] != b'UCMOD\0\0' or head[7] not in (1, 2):
            raise ValueError('not a .ucmod file')
        for _ in range(struct.unpack('<I', head[8:])[0]):
            rel = take(struct.unpack('<H', take(2))[0]).decode()
            size, count = struct.unpack('<QI', take(12))
            t = {'size': size, 'ranges': [], 'crcs': [], 'inserts': []}

            def body(n):
                if with_data:
                    return take(n)
                if f.tell() + n > end:
                    raise ValueError('the file is cut off')
                f.seek(n, 1)
                return None
            for _ in range(count):
                off, n, crc = struct.unpack('<QII', take(16))
                t['ranges'].append((off, n, body(n)))
                t['crcs'].append(crc)
            if head[7] == 2:
                for _ in range(struct.unpack('<I', take(4))[0]):
                    off, n = struct.unpack('<QI', take(12))
                    t['inserts'].append((off, n, body(n)))
            out[rel] = t
    return out


MARKER = '.ucmt-overlay'               # in a second game folder: how it was made (JSON)


def read_marker(folder):
    try:
        with open(os.path.join(folder, MARKER), encoding='utf-8') as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def mount_inputs(mods):
    """What a second game folder is made from: when this is the same as in its marker, it is up to date."""
    out = []
    for m in mods:
        files = [m] if os.path.isfile(m) else sorted(os.path.join(r, f) for r, _, fs in os.walk(m) for f in fs)
        out += [[os.path.abspath(f), os.path.getsize(f), os.stat(f).st_mtime_ns] for f in files]
    return out


def combined(game, mods):
    """{file: {'size', 'ranges', 'crcs', 'inserts'}} of several mods, put together as the .ucmod loader of the port does it."""
    out = {}
    for mod in mods:
        if os.path.isdir(mod):
            w, ins = plan_writes(game, [mod])
            new = {rel.replace(os.sep, '/'): {'size': os.path.getsize(os.path.join(game, rel)), 'ranges': [(o, len(d), d) for o, d in r],
                                              'crcs': [None] * len(r), 'inserts': [(o, len(d), d) for o, d in ins.get(rel, [])]}
                   for rel, r in w.items()}
        else:
            try:
                new = read_ucmod(mod, True)
            except (ValueError, OSError, struct.error) as e:
                sys.exit(f'{mod}: {e}')
        for rel, t in new.items():
            parts = rel.split('/')
            if '..' in parts or '' in parts or os.path.isabs(rel) or ':' in rel or '\\' in rel:
                sys.exit(f'{mod}: it wants to change a file outside the game: {rel}')
            old = out.get(rel)
            if old and old['size'] != t['size']:
                print(f'  ! {os.path.basename(mod)}: {rel}: made for another version of this file than an earlier mod: skipped')
                continue
            if old and not (old['inserts'] and t['inserts']):
                t = {'size': t['size'], 'ranges': old['ranges'] + t['ranges'], 'crcs': old['crcs'] + t['crcs'],
                     'inserts': t['inserts'] or old['inserts']}
            out[rel] = t
    return out


def fits(path, t, rel):
    """Whether a game file is the one the mod was made for."""
    import zlib
    if not os.path.isfile(path) or os.path.getsize(path) != t['size']:
        print(f'  ! {rel}: not the file the mod was made for (another version of the game): it stays unchanged')
        return False
    with open(path, 'rb') as f:
        for (off, n, _), crc in zip(t['ranges'], t['crcs']):
            f.seek(off)
            if crc is not None and zlib.crc32(f.read(n)) != crc:
                print(f'  ! {rel}: its content differs from what the mod was made for: it stays unchanged')
                return False
    return True


def copy_changed(src, dst, t):
    """The game's file with the changes of `t`, as a new file."""
    part = dst + '.part'
    try:
        with open(src, 'rb') as f, open(part, 'w+b') as g:
            cloned = False
            if sys.platform.startswith('linux'):       # (btrfs, xfs: a copy that shares its space with the original)
                try:
                    import fcntl
                    fcntl.ioctl(g.fileno(), 0x40049409, f.fileno())
                    cloned = True
                except OSError:
                    pass
            if not cloned:
                free = shutil.disk_usage(os.path.dirname(dst)).free
                if free < t['size'] + (64 << 20):
                    raise SystemExit(f'Not enough space: {os.path.basename(src)} needs {t["size"] / 2**30:.1f} GB, '
                                     f'{free / 2**30:.1f} GB are free.\nFree some, switch off a mod, or choose another drive for the '
                                     'second game folder.')
                shutil.copyfileobj(f, g, 8 << 20)
            for off, _, data in t['ranges']:
                g.seek(off)
                g.write(data)
            if t['inserts']:
                g.seek(0)
                old, at = g.read(), 0
                g.seek(0)
                for off, _, data in t['inserts']:
                    g.write(old[at:off])
                    g.write(data)
                    at = off
                g.write(old[at:])
        os.replace(part, dst)
    except BaseException:
        if os.path.exists(part):
            os.unlink(part)
        raise


def cmd_mount(args):
    """A second game folder: changed files as copies, everything else as links to the game. An existing one is brought up to
    date; copies that are still right stay."""
    import hashlib
    game, out = os.path.realpath(args.game), os.path.realpath(args.out)
    if args.remove:
        if not os.path.isfile(os.path.join(out, MARKER)):
            sys.exit(f'{out} is not a second game folder made by this tool: nothing removed')
        _remove_overlay(out)
        os.rmdir(out)
        print(f'Removed: {out} (the game itself is untouched)')
        return
    if not os.path.isfile(os.path.join(game, 'eboot.bin')):
        sys.exit(f'{game}: no eboot.bin (the game folder)')
    if os.path.isfile(os.path.join(game, MARKER)):
        sys.exit(f'{game} is itself a second game folder: choose the original one')
    inside = os.path.join(out, '').startswith(os.path.join(game, '')) or os.path.join(game, '').startswith(os.path.join(out, ''))
    if inside:
        sys.exit('The second game folder must not lie in the game folder, or around it.')
    if os.path.isdir(out) and os.listdir(out) and not os.path.isfile(os.path.join(out, MARKER)):
        sys.exit(f'{out} has other files in it: choose an empty or a new folder')
    inputs = mount_inputs(args.mods)
    targets = {rel: t for rel, t in combined(game, args.mods).items() if fits(os.path.join(game, *rel.split('/')), t, rel)}
    for rel, t in targets.items():
        s = os.stat(os.path.join(game, *rel.split('/')))
        h = hashlib.sha256(f'{s.st_size} {s.st_mtime_ns}'.encode())
        for kind in ('ranges', 'inserts'):
            for off, n, data in t[kind]:
                h.update(f'{kind} {off} {n} '.encode() + data)
        t['id'] = h.hexdigest()
    before = read_marker(out)
    had = before.get('files', {}) if before.get('game') == game else {}
    place = lambda rel: os.path.join(out, *rel.split('/'))
    grown = lambda t: t['size'] + sum(n for _, n, _ in t['inserts'])
    keep = {rel for rel, t in targets.items() if had.get(rel) == t['id'] and not _is_link(place(rel)) and
            os.path.isfile(place(rel)) and os.path.getsize(place(rel)) == grown(t)}
    os.makedirs(out, exist_ok=True)

    def mark(files, done):
        with open(os.path.join(out, MARKER), 'w', encoding='utf-8') as f:
            json.dump({'about': 'A second game folder made by the Uncharted ucmod tool. Safe to delete in the tool (Edit > Folders).',
                       'game': game, 'inputs': inputs if done else None, 'files': files}, f, indent=1)
    if before and before.get('game') != game:              # (made for another game folder: all of its links are wrong)
        _remove_overlay(out)
    mark({rel: targets[rel]['id'] for rel in keep}, False)
    for rel in set(had) - keep:                            # (first: their space is needed)
        if os.path.lexists(place(rel)):
            _remove_entry(place(rel))
    real = {'/'.join(rel.split('/')[:i]) for rel in targets for i in range(1, rel.count('/') + 1)}
    made = []

    def build(rel_dir):
        src_dir, dst_dir = os.path.join(game, *rel_dir.split('/')), place(rel_dir)
        entries = {e.name: e.path for e in os.scandir(src_dir)}
        for e in list(os.scandir(dst_dir)):
            if e.name not in entries and not (rel_dir == '' and e.name == MARKER):
                _remove_entry(e.path)
        for name, src in sorted(entries.items()):
            rel, dst = (rel_dir + '/' if rel_dir else '') + name, os.path.join(dst_dir, name)
            if rel in keep:
                continue
            there = os.path.lexists(dst)
            if rel in real:
                if there and (_is_link(dst) or not os.path.isdir(dst)):
                    _remove_entry(dst)
                    there = False
                if not there:
                    os.mkdir(dst)
                build(rel)
            elif rel in targets:
                if there:
                    _remove_entry(dst)
                print(f'  {rel} ({targets[rel]["size"] / 2**20:.0f} MB) ...', flush=True)
                copy_changed(src, dst, targets[rel])
                made.append(rel)
                mark({r: targets[r]['id'] for r in [*keep, *made]}, False)     # (stopped halfway: the finished ones count)
            else:
                if there and (_is_link(dst) or not os.path.isdir(dst)) and os.path.exists(dst) and os.path.samefile(src, dst):
                    continue
                if there:
                    _remove_entry(dst)
                _make_link(dst, src)
    try:
        build('')
    except OSError as e:
        sys.exit(f'The second game folder could not be made: {e}\n(Is the game still running?)')
    mark({rel: t['id'] for rel, t in targets.items()}, True)
    print(f'Second game folder: {out}\n{len(targets)} changed files ({len(made)} new, {len(keep)} kept), everything else is linked')


# ---- meshes and skeletons (export to glTF) ----------------------------------------------------------------------

SEM_POS, SEM_UV, SEM_NORMAL, SEM_TANGENT, SEM_UV2 = 0, 1, 2, 3, 12
VERTEX_TYPES = {0x02: ('<f4', 4), 0x06: ('<f4', 3), 0x10: ('<f4', 2), 0x22: ('<f2', 2), 0x0A: ('<f2', 4)}  # format byte 3
SKELETON_MAGIC = bytes.fromhex('06014841')


class Submesh:
    """One draw of GEOMETRY_1, with its arrays as numpy (positions in metres, Y up, bind pose)."""

    def __init__(self, pak, page, off, index):
        np, _ = _np()
        b = pak.page_data[page]
        self.index = index
        self.record, self.stream_entry, self.skin_record = (page, off), {}, pak.ptr(page, off + 0x60)
        name = pak.ptr(page, off + 0x08)
        self.name = pak.cstr(*name) if name else f'submesh{index}'
        self.material = pak.cstr(*pak.ptr(page, off + 0x48))
        self.short = self.material.split(',')[0].split('/')[-1]
        lod = [p for p in self.name.split('.') if p.startswith('Prototype')]
        self.lod = int(lod[0][9:]) if lod and lod[0][9:].isdigit() else 0      # (the number of its piece in the pak)
        self.piece, self.far = '', False                                       # (set by read_submeshes)
        self.vertices, self.indices = u32(b, off + 0x20), u32(b, off + 0x24)
        n = self.vertices
        self.streams = {}   # semantic -> array
        self.stream_at = {}  # semantic -> (offset in the file, dtype, components)
        tp, to = pak.ptr(page, off + 0x30)
        for s in range(u32(b, off + 0x28)):
            e = to + s * 0x18
            tb = pak.page_data[tp]
            fp, fo = pak.ptr(tp, e + 8)
            fmt = pak.page_data[fp][fo:fo + 4]
            dp, do = pak.ptr(tp, e + 16)
            if fmt[3] not in VERTEX_TYPES:
                raise ValueError(f'{self.name}: unknown vertex format {fmt.hex()}')
            dtype, comps = VERTEX_TYPES[fmt[3]]
            if u16(tb, e + 2) != np.dtype(dtype).itemsize * comps:
                raise ValueError(f'{self.name}: stride {u16(tb, e + 2)} for format {fmt.hex()}')
            self.stream_entry[fmt[0]] = (tp, e)
            self.stream_at[fmt[0]] = (pak.pages[dp][0] + do, dtype, comps)
            self.streams[fmt[0]] = np.frombuffer(pak.page_data[dp], dtype, n * comps, do).reshape(n, comps).astype('<f4')
        ip, io_ = pak.ptr(page, off + 0x40)
        self.tris = np.frombuffer(pak.page_data[ip], '<u2', self.indices, io_)
        self.skin = None    # (influence count per vertex, joints, weights): flat arrays
        sk = pak.ptr(page, off + 0x60)
        if sk:
            sp, so = sk
            total = u32(pak.page_data[sp], so + 4)
            arr = []
            for k, (dtype, count) in enumerate((('<u2', n), ('<u2', n), ('<u2', total), ('<f4', total))):
                p, o = pak.ptr(sp, so + 8 + k * 8)
                arr.append(np.frombuffer(pak.page_data[p], dtype, count, o))
            if int(arr[0].sum()) != total:
                raise ValueError(f'{self.name}: skin influence counts do not add up')
            self.skin = (arr[0], arr[2], arr[3])


def name_hash(text):
    """The game's 32-bit id of a name (CRC-32 without reflection, starting at 0)."""
    h = 0
    for c in text.encode():
        h ^= c << 24
        for _ in range(8):
            h = ((h << 1) ^ 0x04C11DB7 if h & 0x80000000 else h << 1) & 0xFFFFFFFF
    return h


def read_pieces(pak):
    """{number: (name, is a far version, (page, offset))}: a pak holds one or more named pieces (a head, a jacket, ...),
    some of them again as simpler versions for further away (<name>-lod1, -lod2)."""
    found = {}
    for page, off, name in pak.items_of('FOREGROUND_SECTION_2'):
        ref = pak.ptr(page, off + 0x20)
        ref = pak.cstr(*ref).split('.')[0] if ref else ''
        found[int(ref[9:]) if ref.startswith('Prototype') and ref[9:].isdigit() else 0] = (name, (page, off))
    names, out = {n for n, _ in found.values()}, {}
    for number, (name, at) in found.items():
        stem = re.fullmatch(r'(.+)-lod([1-9]\d*)', name)
        far = bool(stem) and (stem[1] in names or any(f'{stem[1]}-lod{k}' in names for k in range(int(stem[2]))))
        out[number] = (name, far, at)
    return out


def read_submeshes(pak):
    out = []
    pieces = read_pieces(pak)
    for page, off, _ in pak.items_of('GEOMETRY_1'):
        d = off + 0x20
        arr = pak.ptr(page, d + 0x10)
        for i in range(u32(pak.page_data[page], d + 0x08) if arr else 0):
            m = Submesh(pak, arr[0], arr[1] + i * 0x88, i)
            m.piece, m.far, _ = pieces.get(m.lod, ('', False, None))
            out.append(m)
    return out


def chosen_pieces(args):
    """{pak name: {piece names}} from --piece PAK:NAME."""
    out = {}
    for x in args.piece:
        pak, _, name = x.partition(':')
        out.setdefault(pak, set()).add(name)
    return out


def read_materials(pak):
    """{full material name: {'textures': [(slot, cooked path)], 'params': {name: [floats]}}} from GEOMETRY_1."""
    out = {}
    for page, off, _ in pak.items_of('GEOMETRY_1'):
        d = off + 0x20
        table = pak.ptr(page, d + 0x50)
        for i in range(u32(pak.page_data[page], d + 0x48) if table else 0):
            mp, m = table[0], table[1] + i * 0x48
            b = pak.page_data[mp]
            mat = {'textures': [], 'params': {}}
            tex, par = pak.ptr(mp, m + 0x28), pak.ptr(mp, m + 0x20)
            for k in range(u32(b, m + 0x38) if tex else 0):
                slot, path = pak.ptr(tex[0], tex[1] + k * 40), pak.ptr(tex[0], tex[1] + k * 40 + 16)
                if slot and path:
                    mat['textures'].append((pak.cstr(*slot).replace('g_tNdFetch', ''), pak.cstr(*path)))
            for k in range(u32(b, m + 0x30) if par else 0):
                e = par[1] + k * 24
                name, val = pak.ptr(par[0], e), pak.ptr(par[0], e + 8)
                n = u32(pak.page_data[par[0]], e + 16)
                if name and val and 1 <= n <= 4:
                    mat['params'].setdefault(pak.cstr(*name), list(struct.unpack_from(f'<{n}f', pak.page_data[val[0]], val[1])))
            out[pak.cstr(*pak.ptr(mp, m))] = mat
    return out


class Skeleton:
    """JOINT_HIERARCHY: joint names, parents and bind matrices (the inverse of the stored inverse bind matrices)."""

    def __init__(self, pak, page, off):
        np, _ = _np()
        b = pak.page_data[page]
        d = off + 0x20
        n = u32(b, d + 4)
        self.pak, self.id = pak, b[d + 0x30:d + 0x34]
        np_, no = pak.ptr(page, d + 0x18)
        self.names = [pak.cstr(*pak.ptr(np_, no + i * 16 + 8)) for i in range(n)]
        self.hashes = [pak.page_data[np_][no + i * 16:no + i * 16 + 4] for i in range(n)]
        base, end = b.find(SKELETON_MAGIC, d, d + u32(b, off + 16)), d + u32(b, off + 16)
        while base >= 0 and u16(b, base + 0x0C) != n:      # (some characters have a second, reduced skeleton)
            base = b.find(SKELETON_MAGIC, base + 4, end)
        if base < 0:
            raise ValueError(f'{pak.path}: skeleton data not found')
        inv = np.frombuffer(b, '<f4', n * 12, base + u32(b, base + 0x30)).reshape(n, 3, 4).astype(np.float64)
        self.bind = np.tile(np.eye(4), (n, 1, 1))
        full = self.bind.copy()
        full[:, :3] = inv
        self.bind = np.linalg.inv(full)
        sub = base + u32(b, base + 0x4C)
        self.parents = [int(x) for x in np.frombuffer(b, '<i4', n * 4, sub + u32(b, sub + 0x14)).reshape(n, 4)[:, 1]]
        # Helper groups (elbow, knee, ...) have no parent: the game moves them itself. For the rig they go under
        # the joint they sit on.
        self.guessed = []
        for i in range(1, n):
            if self.parents[i] < 0:
                dist = [np.abs(self.bind[j][:3, 3] - self.bind[i][:3, 3]).max() if j < i else 9 for j in range(n)]
                self.parents[i] = int(np.argmin(dist))
                self.guessed.append(i)


def model_skeleton_ids(pak):
    return [pak.page_data[p][o + 0x28:o + 0x2C] for p, o, _ in pak.items_of('FOREGROUND_SECTION_2')]


def find_skeleton(pak):
    """The skeleton a model was built for, by id: in its own pak, a *-base.pak, proto.pak (Drake), or any other."""
    ids = model_skeleton_ids(pak)
    if not ids:
        return None
    folder = os.path.dirname(os.path.abspath(pak.path))
    paks = sorted(f for f in os.listdir(folder) if f.endswith('.pak'))
    first = [f for f in paks if f.endswith('-base.pak') or f == 'proto.pak']
    for f in [os.path.basename(pak.path)] + first + [f for f in paks if f not in first]:
        path = os.path.join(folder, f)
        with open(path, 'rb') as fh:   # quick look before parsing
            if ids[0] not in fh.read():
                continue
        try:
            p = Pak(path)
        except ValueError:
            continue
        for page, off, _ in p.items_of('JOINT_HIERARCHY'):
            if p.page_data[page][off + 0x50:off + 0x54] == ids[0]:
                return Skeleton(p, page, off)
    return None


def texture_image(tex, max_size):
    """Pillow image (RGBA, or RGB with Z rebuilt for BC5) of the largest mip not above max_size."""
    np, Image = _np()
    block, bpe = element_layout(tex)
    raw, pos = tex.read(), 0
    for level in range(tex.mips):
        w, h = mip_dims(tex, level)
        ew, eh = (w + block - 1) // block, (h + block - 1) // block
        size = ((ew + 7) & ~7) * ((eh + 7) & ~7) * bpe
        if max(w, h) <= max_size or level == tex.mips - 1:
            break
        pos += size
    pw, ph = (ew + 7) & ~7, (eh + 7) & ~7
    tiles = np.frombuffer(raw, np.uint8, size, pos).reshape(ph // 8, pw // 8, 64, bpe)
    lin = tiles[:, :, np.array(_MORTON)].reshape(ph // 8, pw // 8, 8, 8, bpe).transpose(0, 2, 1, 3, 4)
    lin = lin.reshape(ph, pw, bpe)[:eh, :ew].tobytes()

    class Level:
        fmt = {72: 71, 75: 74, 78: 77, 99: 98, 29: 28, 91: 87}.get(tex.fmt, tex.fmt)
        width, height, faces = w, h, 1
    if tex.fmt in (87, 91):                    # (plain BGRA, which Pillow does not read from a DDS)
        return Image.frombytes('RGBA', (w, h), lin, 'raw', 'BGRA')
    im = Image.open(io.BytesIO(dds_bytes(Level, lin, 1)))
    im.load()
    if tex.fmt == 83:
        a = np.asarray(im.convert('RGB')).astype(np.float32) / 127.5 - 1
        z = np.sqrt(np.clip(1 - a[..., 0] ** 2 - a[..., 1] ** 2, 0, 1))
        return Image.fromarray((np.dstack([a[..., 0], a[..., 1], z]) * 127.5 + 127.5).round().astype(np.uint8))
    return im.convert('RGBA' if im.mode in ('RGBA', 'P') else 'RGB')


class Glb:
    def __init__(self):
        self.bin = bytearray()
        self.doc = {'asset': {'version': '2.0', 'generator': 'ucmt (uncharted-modtools)'}, 'scene': 0,
                    'scenes': [{'nodes': []}], 'nodes': [], 'meshes': [], 'accessors': [], 'bufferViews': [],
                    'materials': [], 'textures': [], 'images': [],
                    'samplers': [{'magFilter': 9729, 'minFilter': 9987, 'wrapS': 10497, 'wrapT': 10497}]}

    def view(self, data, target=None):
        self.bin += b'\0' * (-len(self.bin) % 4)
        v = {'buffer': 0, 'byteOffset': len(self.bin), 'byteLength': len(data)}
        if target:
            v['target'] = target
        self.bin += data
        self.doc['bufferViews'].append(v)
        return len(self.doc['bufferViews']) - 1

    def accessor(self, a, kind, target=None, minmax=False):
        np, _ = _np()
        comp = {'f': 5126, 'u': {1: 5121, 2: 5123, 4: 5125}[a.dtype.itemsize] if a.dtype.kind == 'u' else 0}[a.dtype.kind]
        acc = {'bufferView': self.view(np.ascontiguousarray(a).tobytes(), target), 'componentType': comp,
               'count': len(a), 'type': kind}
        if minmax:
            acc['min'], acc['max'] = [float(x) for x in a.min(0)], [float(x) for x in a.max(0)]
        self.doc['accessors'].append(acc)
        return len(self.doc['accessors']) - 1

    def image(self, im, name):
        buf = io.BytesIO()
        im.save(buf, 'PNG', compress_level=4)
        self.doc['images'].append({'bufferView': self.view(buf.getvalue()), 'mimeType': 'image/png', 'name': name})
        self.doc['textures'].append({'sampler': 0, 'source': len(self.doc['images']) - 1})
        return len(self.doc['textures']) - 1

    def save(self, path):
        doc = {k: v for k, v in self.doc.items() if v != []}
        self.bin += b'\0' * (-len(self.bin) % 4)
        doc['buffers'] = [{'byteLength': len(self.bin)}]
        js = json.dumps(doc, separators=(',', ':')).encode()
        js += b' ' * (-len(js) % 4)
        with open(path, 'wb') as f:
            f.write(struct.pack('<4sIIII', b'glTF', 2, 28 + len(js) + len(self.bin), len(js), 0x4E4F534A) + js)
            f.write(struct.pack('<II', len(self.bin), 0x004E4942) + self.bin)


def _quat(m):
    """Rotation matrix -> quaternion x, y, z, w."""
    np, _ = _np()
    k = np.array([[m[0, 0] - m[1, 1] - m[2, 2], 0, 0, 0], [m[0, 1] + m[1, 0], m[1, 1] - m[0, 0] - m[2, 2], 0, 0],
                  [m[0, 2] + m[2, 0], m[1, 2] + m[2, 1], m[2, 2] - m[0, 0] - m[1, 1], 0],
                  [m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1], m[0, 0] + m[1, 1] + m[2, 2]]]) / 3
    w, v = np.linalg.eigh(k)
    q = v[:, np.argmax(w)]
    return q if q[3] >= 0 else -q


class Rig:
    """One joint list out of the body's skeleton and those of attached models (cloth)."""

    def __init__(self, g):
        self.g, self.names, self.bind, self.parents, self.maps = g, [], [], [], {}
        self.guessed = []

    def add(self, sk):
        np, _ = _np()
        if sk.id in self.maps:
            return self.maps[sk.id]
        first = len(self.names)
        body = list(enumerate(self.names))
        pelvis = self.names.index('pelvis') if 'pelvis' in self.names else 0
        for i, name in enumerate(sk.names):
            parent = first + sk.parents[i] if sk.parents[i] >= 0 else -1
            if body:
                # A cloth joint that mirrors a body joint (l_elbow_suit_cloth_fma: l_elbow, same place) follows it.
                same = [(len(n), j) for j, n in body if (name == n or name.startswith(n + '_'))
                        and np.abs(self.bind[j] - sk.bind[i]).max() < 1e-3]
                if same:
                    parent = max(same)[1]
                elif sk.parents[i] <= 0:   # free cloth joints (simulated in the game): with the hips
                    parent = pelvis
            if name in self.names:
                name = f'{name}.{first}'
            self.names.append(name)
            self.bind.append(sk.bind[i])
            self.parents.append(parent)
        self.guessed += [self.names[first + i] for i in sk.guessed]
        self.maps[sk.id] = first
        return first

    def write(self, armature_name):
        np, _ = _np()
        g = self.g
        base = len(g.doc['nodes'])
        for i, name in enumerate(self.names):
            p = self.parents[i]
            m = self.bind[i] if p < 0 else np.linalg.inv(self.bind[p]) @ self.bind[i]
            u, _, vt = np.linalg.svd(m[:3, :3])
            node = {'name': name, 'translation': [float(x) for x in m[:3, 3]], 'rotation': [float(x) for x in _quat(u @ vt)]}
            kids = [base + j for j, q in enumerate(self.parents) if q == i]
            if kids:
                node['children'] = kids
            g.doc['nodes'].append(node)
        inv = np.linalg.inv(np.array(self.bind)).transpose(0, 2, 1).astype('<f4')  # column-major
        inv[:, :, 3] = [0, 0, 0, 1]
        acc = g.accessor(inv.reshape(-1, 16), 'MAT4')
        roots = [base + i for i, p in enumerate(self.parents) if p < 0]
        g.doc['nodes'].append({'name': armature_name, 'children': roots})
        arm = len(g.doc['nodes']) - 1
        g.doc['scenes'][0]['nodes'].append(arm)
        g.doc['skins'] = [{'name': armature_name, 'inverseBindMatrices': acc,
                           'joints': [base + i for i in range(len(self.names))]}]
        return arm


# (prime-shader's names, then those of the older shaders that Uncharted 1 and 2 use for most things)
COLOR_SLOTS = ('Color1Map', 'g_tColorMap', 'FurColorMap')
NORMAL_SLOTS = ('Normal1Map', 'g_tNormalMap')
ALPHA_SLOTS = ('TransparencyMap', 'HairAlphaMap', 'g_tTransparencyMap')


def write_material(g, name, mat, resident, streams, max_size, cache):
    np, Image = _np()
    short = name.split(',')[0].split('/')[-1].replace(':default', '')

    def find(pred):
        return next((path for slot, path in mat['textures'] if pred(slot, path)), None)

    def image(path):
        t = resident.get(path[:-4] if path.endswith('.ndb') else path)
        if t is None:
            return None
        full, _ = streams.find(t)
        return texture_image(full or t, max_size)

    def tex_name(path):
        return safe_name(path.rsplit('/', 1)[0])

    out = {'name': short, 'pbrMetallicRoughness': {'metallicFactor': 0, 'roughnessFactor': 0.7}, 'doubleSided': True,
           'extras': {'uncharted_material': name, 'textures': {s: tex_name(p) for s, p in mat['textures']},
                      'params': mat['params']}}
    color = find(lambda s, p: s in COLOR_SLOTS)
    alpha = find(lambda s, p: s in ALPHA_SLOTS)
    normal = find(lambda s, p: s in NORMAL_SLOTS) or find(
        lambda s, p: tex_name(p).endswith('-normal') and 'detail' not in p and 'wrinkle' not in p)
    if color or alpha:
        key = (color, alpha)
        if key not in cache:
            im = image(color) if color else None
            a = image(alpha) if alpha else None
            if a is not None:
                a = a.convert('RGB').getchannel('G')
                im = im.convert('RGB') if im is not None else Image.new('RGB', a.size, (128, 128, 128))
                size = max(im.size, a.size)
                im, a = im.resize(size), a.resize(size)
                im.putalpha(a)
            elif im is not None:
                im = im.convert('RGB')
            label = tex_name(color or alpha) + ('_with-alpha' if a is not None else '')
            cache[key] = g.image(im, label) if im is not None else None
        if cache[key] is not None:
            out['pbrMetallicRoughness']['baseColorTexture'] = {'index': cache[key]}
        if alpha:
            hair = any(s == 'HairAlphaMap' for s, _ in mat['textures']) or name.endswith(',hair.fx')
            out.update({'alphaMode': 'MASK', 'alphaCutoff': 0.3} if hair else {'alphaMode': 'BLEND'})
    # The shader multiplies the colour map by these (the suit's 0.4 makes it dark). glTF allows at most 1.
    tint = (mat['params'].get('g_colorTint1') or [1, 1, 1])[:3]
    bright = (mat['params'].get('g_colorBrightness1') or [1])[0]
    factor = [min(1.0, max(0.0, c * bright)) for c in tint]
    if len(factor) == 3 and factor != [1, 1, 1]:
        out['pbrMetallicRoughness']['baseColorFactor'] = factor + [1.0]
    if normal:
        if normal not in cache:
            im = image(normal)
            if im is not None:  # the game's maps are DirectX style (green down); glTF and Blender want green up
                r, gr, b = im.convert('RGB').split()
                im = Image.merge('RGB', (r, gr.point(lambda v: 255 - v), b))
            cache[normal] = g.image(im, tex_name(normal) + '_gl') if im is not None else None
        if cache[normal] is not None:
            out['normalTexture'] = {'index': cache[normal]}
    g.doc['materials'].append(out)
    return len(g.doc['materials']) - 1


def cmd_export_mesh(args):
    np, _ = _np()
    paks = [Pak(p) for p in [args.pak] + args.with_pak]
    stem = os.path.splitext(os.path.basename(args.pak))[0]
    out = args.out or stem + '.glb'
    g = Glb()
    rig = Rig(g)
    parts = []
    for pak in paks:
        sk = find_skeleton(pak)
        base = os.path.splitext(os.path.basename(pak.path))[0]
        if sk is None:
            print(f'{base}: no skeleton found, exported without bones')
        else:
            first = rig.add(sk)
            print(f'{base}: {len(sk.names)} joints from {os.path.basename(sk.pak.path)}')
        parts.append((pak, base, sk, first if sk else 0))
    arm = rig.write(stem + '_rig') if rig.names else None
    streams = Streams(args.pak)
    mats, cache, mesh_nodes = {}, {}, []
    total_v = total_t = 0
    only = chosen_pieces(args)
    for pak, base, sk, first in parts:
        materials = read_materials(pak)
        resident = {}
        for p, o, _ in pak.items_of('VRAM_DESC'):
            t = Texture(pak, p, o)
            resident[t.key] = t
        for m in read_submeshes(pak):
            if args.lod != 'all' and (m.far or base in only and m.piece not in only[base]):
                continue
            if 'shadowblocker' in m.material and not args.shadow:
                continue
            s = m.streams
            attr = {'POSITION': g.accessor(s[SEM_POS], 'VEC3', 34962, True)}
            if SEM_NORMAL in s:
                nrm = s[SEM_NORMAL][:, :3]
                attr['NORMAL'] = g.accessor(nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9), 'VEC3', 34962)
            if SEM_TANGENT in s:
                tan = s[SEM_TANGENT].copy()
                tan[:, :3] /= np.maximum(np.linalg.norm(tan[:, :3], axis=1, keepdims=True), 1e-9)
                attr['TANGENT'] = g.accessor(tan, 'VEC4', 34962)
            for k, sem in enumerate(x for x in (SEM_UV, SEM_UV2) if x in s):
                attr[f'TEXCOORD_{k}'] = g.accessor(s[sem], 'VEC2', 34962)
            if m.skin and sk:
                counts, joints, weights = m.skin
                width = -(-int(counts.max()) // 4) * 4
                row = np.repeat(np.arange(m.vertices), counts)
                col = np.arange(len(joints)) - np.repeat(np.cumsum(counts.astype(np.int64)) - counts, counts)
                J, W = np.zeros((m.vertices, width), '<u2'), np.zeros((m.vertices, width), '<f4')
                J[row, col], W[row, col] = joints + first, weights
                W /= W.sum(1, keepdims=True)
                for k in range(width // 4):
                    attr[f'JOINTS_{k}'] = g.accessor(J[:, k * 4:k * 4 + 4], 'VEC4', 34962)
                    attr[f'WEIGHTS_{k}'] = g.accessor(W[:, k * 4:k * 4 + 4], 'VEC4', 34962)
            # The game's own vertex number: an edited mesh can be matched back to the pak with it.
            attr['_UCMT_VID'] = g.accessor(np.arange(m.vertices, dtype='<f4'), 'SCALAR', 34962)
            if m.material not in mats:
                mats[m.material] = write_material(g, m.material, {'textures': [], 'params': {}} if args.no_tex else
                                                  materials.get(m.material, {'textures': [], 'params': {}}),
                                                  resident, streams, args.tex_size, cache)
            label = m.short.replace(':default', '').replace(':', '-')
            name = f'{base}.{label}.{m.index}' + (f'.lod{m.lod}' if args.lod == 'all' else '')
            g.doc['meshes'].append({'name': name, 'primitives': [{
                'attributes': attr, 'indices': g.accessor(m.tris, 'SCALAR', 34963), 'material': mats[m.material]}],
                'extras': {'uncharted_pak': base, 'uncharted_submesh': m.index}})
            node = {'name': name, 'mesh': len(g.doc['meshes']) - 1}
            if m.skin and sk:
                node['skin'] = 0
            g.doc['nodes'].append(node)
            mesh_nodes.append(len(g.doc['nodes']) - 1)
            total_v += m.vertices
            total_t += m.indices // 3
            print(f'  {name}: {m.vertices} vertices, {m.indices // 3} triangles')
    if arm is not None:
        g.doc['nodes'][arm]['children'] += mesh_nodes
    else:
        g.doc['scenes'][0]['nodes'] += mesh_nodes
    g.save(out)
    print(f'{os.path.abspath(out)}: {len(mesh_nodes)} meshes, {total_v} vertices, {total_t} triangles, '
          f'{len(rig.names)} bones, {len(g.doc["images"])} textures, {os.path.getsize(out) / 2**20:.1f} MiB')
    if rig.guessed:
        print(f'  ({len(rig.guessed)} helper bones are driven by the game and have no parent there; '
              f'here they follow the joint they sit on)')


# ---- importing edited meshes ------------------------------------------------------------------------------------
# Moved and removed vertices are written over the game's own arrays (removed triangles become empty ones). With new
# vertices, UVs or weights the mesh is rebuilt at the end of the pak's pages (PakGrower). Vertices are matched by _UCMT_VID (the game's vertex number, exported by export-mesh), so Blender may reorder or split them.

GLTF_TYPES = {5120: 'i1', 5121: 'u1', 5122: '<i2', 5123: '<u2', 5125: '<u4', 5126: '<f4'}
GLTF_COMPS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
NEVER = 100000.0   # metres: a detail level that starts this far away is never shown
MOVED = 5e-5   # metres; Blender's round trip alone stays under 2e-5


def read_glb(path):
    """{object name: {attribute: array}} of a .glb (the primitives of an object joined)."""
    np, _ = _np()
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'glTF':
        sys.exit(f'{path}: not a .glb file (in Blender: Export > glTF 2.0, format glTF Binary)')
    n = u32(data, 12)
    doc, blob = json.loads(data[20:20 + n]), data[28 + n:]

    def array(i):
        a = doc['accessors'][i]
        v = doc['bufferViews'][a['bufferView']]
        dtype, comps = np.dtype(GLTF_TYPES[a['componentType']]), GLTF_COMPS[a['type']]
        start, stride = v.get('byteOffset', 0) + a.get('byteOffset', 0), v.get('byteStride') or dtype.itemsize * comps
        return np.ndarray((a['count'], comps), dtype, blob, start, (stride, dtype.itemsize)).copy()
    out = {}
    for node in doc['nodes']:
        if 'mesh' not in node:
            continue
        prims, tris, first, made_of = [], [], 0, []
        for p in doc['meshes'][node['mesh']]['primitives']:
            if p.get('mode', 4) != 4:
                continue               # loose edges and points
            prims.append({k: array(i) for k, i in p['attributes'].items()})
            n = len(prims[-1]['POSITION'])
            made_of += [doc['materials'][p['material']].get('name', '?') if 'material' in p else 'none'] * n
            tris.append((array(p['indices'])[:, 0] if 'indices' in p else np.arange(n)).astype(np.int64) + first)
            first += n
        if not prims:
            continue
        obj = {k: np.concatenate([p[k] for p in prims]) for k in prims[0] if all(k in p for p in prims)}
        obj['tris'] = np.concatenate(tris).reshape(-1, 3)
        obj['made_of'] = np.array(made_of)
        if 'skin' in node:
            obj['joint_names'] = [doc['nodes'][j].get('name', '') for j in doc['skins'][node['skin']]['joints']]
        obj['moved_object'] = any(k in node for k in ('translation', 'rotation', 'scale', 'matrix'))
        out[node['name']] = obj
    return out


def original_skin(m, width):
    """Joints and weights of m as (vertices, width) arrays, the unused places 0."""
    np, _ = _np()
    counts, joints, weights = m.skin
    counts = counts.astype(np.int64)
    J, W = np.zeros((m.vertices, width), np.int64), np.zeros((m.vertices, width))
    row = np.repeat(np.arange(m.vertices), counts)
    col = np.arange(len(joints)) - np.repeat(np.cumsum(counts) - counts, counts)
    J[row, col], W[row, col] = joints, weights
    return J, W


def object_skin(obj, names, label):
    """Joints (numbers in the game skeleton `names`) and weights of an edited object, or None."""
    np, _ = _np()
    sets = sorted(k for k in obj if k.startswith('JOINTS_'))
    if not sets or 'joint_names' not in obj:
        return None
    J = np.concatenate([obj[k] for k in sets], 1).astype(np.int64)
    W = []
    for k in sets:
        w = obj['WEIGHTS_' + k[7:]]
        W.append(w.astype(np.float64) / (1 if w.dtype.kind == 'f' else np.iinfo(w.dtype).max))
    W = np.concatenate(W, 1)
    table = np.array([names.index(n) if n in names else -1 for n in obj['joint_names']])
    J = table[J]
    # (Blender puts vertices without any weight on a bone it calls neutral_bone: reported later, as what they are)
    real = np.array([n != 'neutral_bone' for n in obj['joint_names']])[np.concatenate([obj[k] for k in sets], 1).astype(np.int64)]
    foreign = (J < 0) & (W > 1e-4) & real
    if foreign.any():
        print(f'  ! {label}: {int(foreign.any(1).sum())} vertices are weighted to bones this model does not have '
              '(another part\'s, or new ones): those weights are dropped')
    W = np.where(J < 0, 0, W)
    J = np.maximum(J, 0)
    return J, W


def surface_tangents(pos, nrm, uv, tris):
    """Tangents as the game stores them: along +U, w so that cross(N, T) * w points to -V."""
    np, _ = _np()
    a, b, c = (pos[tris[:, k]].astype(np.float64) for k in range(3))
    ua, ub, uc = (uv[tris[:, k]].astype(np.float64) for k in range(3))
    d1, d2 = ub - ua, uc - ua
    det = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    s = np.where(np.abs(det) > 1e-12, np.sign(det), 0)[:, None]   # (weighted by the area, not divided by it)
    tu = ((b - a) * d2[:, 1:] - (c - a) * d1[:, 1:]) * s
    tv = ((c - a) * d1[:, :1] - (b - a) * d2[:, :1]) * s
    tu /= np.maximum(np.linalg.norm(tu, axis=1, keepdims=True), 1e-12)
    tv /= np.maximum(np.linalg.norm(tv, axis=1, keepdims=True), 1e-12)
    T, B = np.zeros((len(pos), 3)), np.zeros((len(pos), 3))
    for k in range(3):
        np.add.at(T, tris[:, k], tu)
        np.add.at(B, tris[:, k], tv)
    T -= nrm * (T * nrm).sum(1, keepdims=True)
    length = np.linalg.norm(T, axis=1, keepdims=True)
    side = np.where(np.abs(nrm[:, :1]) < 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]])
    side = np.cross(nrm, side)
    T = np.where(length > 1e-6, T / np.maximum(length, 1e-12), side / np.maximum(np.linalg.norm(side, axis=1, keepdims=True), 1e-12))
    w = np.where((np.cross(nrm, T) * B).sum(1) < 0, 1.0, -1.0)
    return np.concatenate([T, w[:, None]], 1)


def mesh_change(m, obj, label, names):
    """What an edited object changes on submesh m: None, or a dict with
    'arrays'   what the mod stores (ids/pos/nrm/tris: written over the game's arrays; or v_*: a rebuilt mesh)
    'shift', 'gone'  per game vertex: how far it moved, whether it was removed (for the shadow mesh)
    'added'    None or (positions, normals, joints, weights, triangles) of new surfaces."""
    np, _ = _np()
    if obj['moved_object']:
        print(f'  ! {label}: the object itself was moved, rotated or scaled; that is ignored (apply it to the mesh: '
              'Ctrl+A in Blender)')
    P, N, tris = obj['POSITION'].astype(np.float64), obj['NORMAL'].astype(np.float64), obj['tris']
    N = N / np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)
    old = m.streams[SEM_POS].astype(np.float64)
    count = len(P)
    if '_UCMT_VID' in obj:
        raw = obj['_UCMT_VID'][:, 0].astype(np.float64)
    else:
        print(f'  ! {label}: no vertex numbers in the file (tick Data > Mesh > Attributes when exporting): '
              'the whole mesh is rebuilt from it')
        raw = np.full(count, -1.0)
    vid = np.round(raw).astype(np.int64)
    known = (np.abs(raw - vid) < 1e-3) & (vid >= 0) & (vid < m.vertices)
    if known.any() and count > 3 and (vid[known] == vid[known][0]).all():
        known[:] = False     # a new part joined into an emptied object: Blender gives all its vertices number 0
    vid = np.where(known, vid, 0)
    # Copies made in Blender (extrude, duplicate, subdivide) carry the number of the vertex they came from: of all
    # places with one number, the one nearest to the game's vertex is that vertex, the others are new.
    dist = np.where(known, np.linalg.norm(P - old[vid], axis=1), np.inf)
    order = np.lexsort((dist, np.where(known, vid, -1)))
    lead = np.full(m.vertices, -1)
    rev = order[::-1]
    lead[vid[rev][known[rev]]] = rev[known[rev]]
    matched = known & (np.linalg.norm(P - P[np.maximum(lead[vid], 0)], axis=1) < 2e-5)
    new = ~matched
    # Changed UVs and weights
    uv_sem = SEM_UV if SEM_UV in m.streams else SEM_UV2 if SEM_UV2 in m.streams else None
    uv_new = np.zeros(count, bool)
    if uv_sem is not None and 'TEXCOORD_0' in obj:
        uv_new = matched & (np.abs(obj['TEXCOORD_0'] - m.streams[uv_sem][vid]).max(1) > 2e-3)
    skin_new = np.zeros(count, bool)
    given = object_skin(obj, names, label) if m.skin and names else None
    if m.skin:
        width = int(m.skin[0].max())
        J0, W0 = original_skin(m, width)
        if given is not None:
            Jg, Wg = given
            # Blender writes the strongest 4 (unless told otherwise), scaled to 1: compared on the bones it kept.
            kept = np.zeros((count, width))
            for k in range(Jg.shape[1]):
                kept += np.where((J0[vid] == Jg[:, k:k + 1]) & (W0[vid] > 0), Wg[:, k:k + 1], 0)
            base = np.where(kept > 0, W0[vid], 0)
            total = base.sum(1, keepdims=True)
            same = np.abs(kept - base / np.maximum(total, 1e-9)).max(1) < 0.02
            lost = np.where(kept > 0, 0, W0[vid]).max(1)
            least = np.where(kept > 0, W0[vid], 9).min(1)
            full = (Wg > 1e-4).sum(1) >= 4
            same &= (Wg.sum(1) - kept.sum(1) < 0.02) & ((lost <= least + 0.01) & full | (lost < 0.02))
            skin_new = matched & ~same
    tris = tris[(tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])]
    used = np.zeros(count, bool)
    used[tris] = True
    new, uv_new, skin_new = new & used, uv_new & used, skin_new & used
    alive = np.zeros(m.vertices, bool)
    alive[vid[matched & used]] = True
    drawn = np.zeros(m.vertices, bool)
    drawn[m.tris] = True
    gone = drawn & ~alive
    pos0, nrm0 = old.copy(), m.streams[SEM_NORMAL][:, :3].astype(np.float64)
    sel = matched & used
    pos0[vid[sel]] = P[sel]
    total = np.zeros_like(nrm0)
    np.add.at(total, vid[sel], N[sel])
    length = np.linalg.norm(total, axis=1, keepdims=True)
    good = length[:, 0] > 1e-6
    nrm0[good] = total[good] / length[good]
    shift = pos0 - old
    moved = np.linalg.norm(shift, axis=1) > MOVED
    shift[~moved] = 0
    pos0[~moved] = old[~moved]
    out = {'arrays': {}, 'shift': shift, 'gone': gone, 'added': None}
    old_tris = m.tris.reshape(-1, 3).astype(np.int64)

    def canon(t):      # triangles as a sorted set, each starting at its smallest corner
        k = t.argmin(1)
        t = np.stack([np.take_along_axis(t, (k[:, None] + i) % 3, 1)[:, 0] for i in range(3)], 1)
        return t[np.lexsort(t.T[::-1])]
    words = []
    if moved.any():
        words.append(f'{int(moved.sum())} vertices moved, up to {np.linalg.norm(shift, axis=1).max() * 100:.1f} cm')
    touched = moved.copy()
    touched[old_tris[moved[old_tris].any(1)]] = True
    touched &= alive
    if not new.any() and not uv_new.any() and not skin_new.any():
        ids = np.nonzero(touched)[0]
        if len(ids):
            out['arrays'].update(ids=ids.astype('<u4'), pos=pos0[ids].astype('<f4'), nrm=nrm0[ids].astype('<f4'))
        t = vid[tris]
        t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
        real = old_tris[(old_tris[:, 0] != old_tris[:, 1]) & (old_tris[:, 1] != old_tris[:, 2]) & (old_tris[:, 0] != old_tris[:, 2])]
        if len(t) != len(real) or (canon(t) != canon(real)).any():
            if len(t) <= len(old_tris):
                full = np.zeros_like(old_tris)      # removed triangles: all three corners the same, nothing is drawn
                full[:len(t)] = t
                out['arrays']['tris'] = full.astype('<u2').ravel()
                words.append(f'{len(real) - len(t)} triangles removed')
            else:
                new[:] = used                       # more triangles on the same vertices: rebuilt below
        if not new.any():
            if not words:
                return None
            print(f'  {label}: ' + ', '.join(words))
            return out
        new[:] = False
    # Rebuilt: every vertex as a set of streams; the game's own values wherever the edit left them alone.
    row = {}
    use = np.nonzero(used)[0]
    v, is_new = vid[use], new[use]
    pos = np.where(is_new[:, None], P[use], pos0[v])
    nrm = np.where((is_new | touched[v])[:, None], N[use], m.streams[SEM_NORMAL][v, :3])
    row[SEM_POS] = pos
    n4 = m.streams[SEM_NORMAL][v].astype(np.float64)
    n4[:, :3] = nrm
    if n4.shape[1] == 4:
        n4[is_new, 3] = 1
    row[SEM_NORMAL] = n4
    fresh_uv = is_new | uv_new[use]
    if uv_sem is not None:
        uv = obj['TEXCOORD_0'][use, :2] if 'TEXCOORD_0' in obj else np.zeros((len(use), 2))
        row[uv_sem] = np.where(fresh_uv[:, None], uv, m.streams[uv_sem][v])
        if uv_sem != SEM_UV2 and SEM_UV2 in m.streams:
            uv2 = obj['TEXCOORD_1'][use, :2] if 'TEXCOORD_1' in obj else uv
            uv2 = np.where((uv2 == 0).all(1, keepdims=True), uv, uv2)
            row[SEM_UV2] = np.where(is_new[:, None], uv2, m.streams[SEM_UV2][v])
    renum = np.zeros(count, np.int64)
    renum[use] = np.arange(len(use))
    T3 = renum[tris]
    if SEM_TANGENT in m.streams:
        made = surface_tangents(pos, nrm, row[uv_sem], T3)
        keep = m.streams[SEM_TANGENT][v].astype(np.float64)
        flat = keep[:, :3] - nrm * (keep[:, :3] * nrm).sum(1, keepdims=True)
        length = np.linalg.norm(flat, axis=1, keepdims=True)
        keep[:, :3] = np.where(touched[v][:, None] & (length > 1e-3), flat / np.maximum(length, 1e-9), keep[:, :3])
        row[SEM_TANGENT] = np.where(fresh_uv[:, None], made, keep)
    for sem in m.streams:              # (vertex colours: new vertices get the usual one of the mesh)
        if sem not in row:
            row[sem] = np.where(is_new[:, None], np.median(m.streams[sem], axis=0), m.streams[sem][v].astype(np.float64))
    if m.skin:
        fresh_skin = is_new | skin_new[use]
        if fresh_skin.any() and given is None:
            sys.exit(f'{label}: new vertices without bone weights: parent the new part to the armature')
        width = max(J0.shape[1], given[0].shape[1] if given is not None else 0)
        J, W = np.zeros((len(use), width), np.int64), np.zeros((len(use), width))
        J[:, :J0.shape[1]], W[:, :W0.shape[1]] = J0[v], W0[v]
        if given is not None:
            f = np.nonzero(fresh_skin)[0]
            J[f], W[f] = 0, 0
            J[f, :given[0].shape[1]], W[f, :given[0].shape[1]] = given[0][use[f]], given[1][use[f]]
        bare = W.sum(1) < 1e-4
        if bare.any():
            parts = ', '.join(sorted(set(obj['made_of'][use[bare]].tolist())))
            sys.exit(f'! {label}: {int(bare.sum())} new vertices have no bone weights, so the game could not move them. In Blender '
                     f'they are the part with the material: {parts}\n'
                     '  It was joined without being fitted to the game\'s skeleton. Either give it weights (a vertex group named '
                     'like a bone, for example pelvis),\n  or start again from the imported character: select that part first, '
                     'Shift+click the main mesh, then run fit_character.py.')
        W = np.where(W < 1e-4, 0, W)
        W /= W.sum(1, keepdims=True)
        row['J'], row['W'] = J, W
    # Equal vertices once (Blender may write one several times)
    packed = np.concatenate([np.round(np.asarray(a, np.float64) * 65536) for a in row.values()], 1)
    _, first, inverse = np.unique(packed, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    order = np.argsort(first)
    rank = np.empty(len(order), np.int64)
    rank[order] = np.arange(len(order))
    T3, pick = rank[inverse][T3], first[order]
    if len(pick) > 65535:
        sys.exit(f'{label}: {len(pick)} vertices: one mesh can have at most 65535')
    for sem, a in row.items():
        if sem not in ('J', 'W'):
            out['arrays'][f'v_{sem}'] = a[pick].astype('<f4')
    out['arrays']['v_tris'] = T3.astype('<u2').ravel()
    if m.skin:
        W, J = row['W'][pick], row['J'][pick]
        on = W > 0
        out['arrays'].update(v_counts=on.sum(1).astype('<u2'), v_joints=J[on].astype('<u2'), v_weights=W[on].astype('<f4'))
    fresh = is_new[pick]
    if fresh.any():
        at = fresh[T3].any(1)
        ids = np.unique(T3[at])
        back = np.zeros(len(pick), np.int64)
        back[ids] = np.arange(len(ids))
        out['added'] = (pos[pick][ids], nrm[pick][ids], row['J'][pick][ids] if m.skin else None,
                        row['W'][pick][ids] if m.skin else None, back[T3[at]])
        words.append(f'{int(fresh.sum())} vertices added')
    if gone.any():
        words.append(f'{int(gone.sum())} vertices removed')
    if uv_new.any():
        words.append(f'UVs changed on {int(uv_new.sum())}')
    if skin_new.any():
        words.append(f'weights changed on {int(skin_new.sum())}')
    print(f'  {label}: ' + ', '.join(words) + f' ({m.vertices} -> {len(pick)} vertices, {len(real_tris(old_tris))} -> {len(T3)} triangles)')
    return out


def real_tris(t):
    return t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]


def removed_mesh(m):
    np, _ = _np()
    gone = np.zeros(m.vertices, bool)
    gone[m.tris] = True
    return {'arrays': {'tris': np.zeros(m.indices, '<u2')}, 'shift': np.zeros((m.vertices, 3)), 'gone': gone, 'added': None}


def shadow_change(m, parts):
    """The invisible shadow mesh follows the visible ones: `parts` is [(submesh, its change or None)]. Moved: its
    vertices take the shift of the visible vertices within 1.5 cm. Removed: triangles only near removed surfaces go.
    Added: the new surfaces are added to it."""
    np, _ = _np()
    old, shift, gone, added = [], [], [], []
    for vis, c in parts:
        old.append(vis.streams[SEM_POS])
        shift.append(c['shift'] if c else np.zeros((vis.vertices, 3)))
        gone.append(c['gone'] if c else np.zeros(vis.vertices, bool))
        if c and c['added']:
            added.append(c['added'])
    old, shift, gone = np.concatenate(old).astype(np.float64), np.concatenate(shift), np.concatenate(gone)
    pts = m.streams[SEM_POS].astype(np.float64)
    move, dead = np.zeros_like(pts), np.zeros(len(pts), bool)
    left, lost = old[~gone], old[gone]
    shift = shift[~gone]
    replaced = len(left) == 0            # everything is new: only the added surfaces cast a shadow
    if replaced:
        dead[:] = True
    elif len(left) < 5:
        left, shift = np.repeat(left, 5, 0), np.repeat(shift, 5, 0)
    for i in range(0, 0 if replaced else len(pts), 256):
        d = np.linalg.norm(pts[i:i + 256, None] - left[None], axis=2)
        near = np.argpartition(d, 4, axis=1)[:, :4]
        dn = np.take_along_axis(d, near, 1)
        w = np.where(dn < 0.015, 1 / (dn + 1e-5) ** 2, 0)
        total = w.sum(1, keepdims=True)
        move[i:i + 256] = np.where(total > 0, (w[..., None] * shift[near]).sum(1) / np.maximum(total, 1e-9), 0)
        if len(lost):
            dl = np.linalg.norm(pts[i:i + 256, None] - lost[None], axis=2).min(1)
            dead[i:i + 256] = (dl < 0.01) & (dl < dn.min(1)) & (dn.min(1) > 0.01)
    tri = m.tris.reshape(-1, 3).astype(np.int64)
    drop = dead[tri].all(1)
    moved = np.linalg.norm(move, axis=1) > MOVED
    if not moved.any() and not drop.any() and not added:
        return None
    pos = pts + np.where(moved[:, None], move, 0)
    touched = moved.copy()
    touched[tri[moved[tri].any(1)]] = True

    def vertex_normals(p):
        f = np.cross(p[tri[:, 1]] - p[tri[:, 0]], p[tri[:, 2]] - p[tri[:, 0]])
        v = np.zeros_like(p)
        for k in range(3):
            np.add.at(v, tri[:, k], f)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
    # Each normal turns the way the surface around it turned.
    nrm = m.streams[SEM_NORMAL][:, :3].astype(np.float64)
    turned = nrm + vertex_normals(pos) - vertex_normals(pts)
    turned /= np.maximum(np.linalg.norm(turned, axis=1, keepdims=True), 1e-9)
    nrm = np.where(touched[:, None], turned, nrm)
    out, words = {}, []
    if moved.any():
        words.append(f'{int(moved.sum())} vertices follow')
    if drop.any():
        words.append(f'{int(drop.sum())} triangles removed')
    n_new = sum(len(a[0]) for a in added)
    if replaced and added:
        words = ['replaced']
    if added and len(pts) + n_new > 65535:
        print('  ! the shadow mesh is full: the new parts cast no shadow')
        added = []
    if not added:
        ids = np.nonzero(touched)[0]
        if len(ids):
            out.update(ids=ids.astype('<u4'), pos=pos[ids].astype('<f4'), nrm=nrm[ids].astype('<f4'))
        if drop.any():
            full = np.zeros_like(tri)
            full[:(~drop).sum()] = tri[~drop]
            out['tris'] = full.astype('<u2').ravel()
    else:
        words.append(f'{n_new} vertices added')
        n4 = m.streams[SEM_NORMAL].astype(np.float64).copy()
        n4[:, :3] = nrm
        P, N, T, counts, joints, weights, at = [], [], [], [], [], [], 0
        if not replaced:
            P, N, T = [pos], [n4], [tri[~drop]]
            counts, joints, weights = [m.skin[0]], [m.skin[1]], [m.skin[2]]
            at = len(pts)
        for ap, an, aj, aw, at3 in added:
            P.append(ap)
            N.append(np.concatenate([an, np.ones((len(an), n4.shape[1] - 3))], 1))
            T.append(at3 + at)
            on = aw > 0
            counts.append(on.sum(1))
            joints.append(aj[on])
            weights.append(aw[on])
            at += len(ap)
        out.update({f'v_{SEM_POS}': np.concatenate(P).astype('<f4'), f'v_{SEM_NORMAL}': np.concatenate(N).astype('<f4'),
                    'v_tris': np.concatenate(T).astype('<u2').ravel(), 'v_counts': np.concatenate(counts).astype('<u2'),
                    'v_joints': np.concatenate(joints).astype('<u2'), 'v_weights': np.concatenate(weights).astype('<f4')})
    return out, ', '.join(words)


PAGE_MAX = 0x200000   # the game's package pages: at most 2 MB, allocated in 32 KB steps by the size in the page table


class NoRoom(Exception):
    pass


def unused_room(pak, meshes, rebuilt, removed):
    """[[page, start, end]]: where the arrays of rebuilt meshes lie, which nothing uses any more, and those of removed ones
    but for their first 3 vertices. Only up to the next place that any other pointer of the file leads to."""
    slots, ranges, kept = set(), [], []

    def add(slot, size, keep=0):
        slots.add(slot)
        page, at = pak.ptr(*slot)
        ranges.append((page, at, at + size))
        if keep:
            kept.append((page, at, at + keep))
    for m in meshes:
        if m.index not in rebuilt and m.index not in removed:
            continue
        n = 3 if m.index in removed else 0
        for sem, (page, e) in m.stream_entry.items():
            stride = u16(pak.page_data[page], e + 2)
            add((page, e + 0x10), m.vertices * stride, n * stride)
        add((m.record[0], m.record[1] + 0x40), m.indices * 2, n * 2)
        if m.skin:
            page, e = m.skin_record
            total, some = len(m.skin[1]), int(m.skin[0][:n].sum())
            for k, (size, keep) in enumerate(((m.vertices * 2, n * 2), (m.vertices * 2, n * 2), (total * 2, some * 2),
                                              (total * 4, some * 4))):
                add((page, e + 8 + k * 8), size, keep)
    others = {}
    for slot in pak.fixups:
        if slot not in slots:
            page, at = pak.ptr(*slot)
            others.setdefault(page, []).append(at)
    for page, at, _, _ in pak.items:
        others.setdefault(page, []).append(at)
    out = []
    for page, a, b in ranges:
        b = min([b] + [t for t in others.get(page, []) if a <= t < b])
        if b > a:
            out.append([page, a, b])
    out.sort()
    joined = []
    for page, a, b in out:             # (the gap up to the next multiple of 16 is padding)
        if joined and joined[-1][0] == page and a <= (joined[-1][2] + 15) & ~15:
            joined[-1][2] = max(joined[-1][2], b)
        else:
            joined.append([page, a, b])
    for page, a, b in kept:
        cut = []
        for q, c, d in joined:
            cut += [[q, c, d]] if q != page or b <= c or d <= a else [[q, c, a], [q, b, d]]
        joined = cut
    return [[p, (a + 15) & ~15, b] for p, a, b in joined if b - ((a + 15) & ~15) >= 16]


class PakGrower:
    """Room for new data at the end of a pak's pages. finish() gives the header changes and the bytes to insert."""

    def __init__(self, pak):
        self.pak = pak
        self.new = {}    # page -> bytearray appended after its (16-byte aligned) end
        self.asked = None      # while the sizes are only collected: [size]
        self.places = []       # then: where each goes
        self.reused = set()    # the meshes whose old room is in `free` or was in it
        self.free = []   # [page, start, end] of room inside the pages (unused_room), taken when the pages are full

    def end(self, page):
        return (self.pak.pages[page][1] + 15) & ~15

    def alloc(self, data, writes):
        size = len(data)
        if self.asked is not None:
            self.asked.append(size)
            return 0, 0
        if self.places:
            page, at, inside = self.places.pop(0)
            if inside:
                writes.append((self.pak.pages[page][0] + at, bytes(data)))
            else:
                room = self.new[page]
                room[at - self.end(page):at - self.end(page) + size] = data
            return page, at
        data = bytes(data) + b'\0' * (-len(data) % 16)
        last = len(self.pak.pages) - 1      # (the last page holds the load tables; not used unless it is the only one)
        pages = sorted(range(max(last, 1)), key=lambda p: (p not in self.new, self.end(p)))
        for p in pages:
            at = self.end(p) + len(self.new.get(p, b''))
            if at + len(data) <= PAGE_MAX:
                self.new.setdefault(p, bytearray()).extend(data)
                return p, at
        raise NoRoom(size)

    def arrange(self):
        """Gives every size in `asked` a place, the largest first: in the smallest room that holds it."""
        last, sizes, self.asked = len(self.pak.pages) - 1, self.asked, None
        ends = [[p, self.end(p) + len(self.new.get(p, b'')), PAGE_MAX] for p in range(max(last, 1))]
        self.places = [None] * len(sizes)
        for i in sorted(range(len(sizes)), key=lambda i: -sizes[i]):
            size = sizes[i]
            fit = [(r[2] - r[1], k, r) for k, r in enumerate(self.free) if r[2] - r[1] >= size] or \
                  [(r[2] - r[1], k, r) for k, r in enumerate(ends) if r[2] - r[1] >= (size + 15) & ~15]
            if not fit:
                raise NoRoom(size)
            r = min(fit)[2]
            self.places[i] = (r[0], r[1], any(r is f for f in self.free))
            r[1] = min(r[1] + ((size + 15) & ~15), r[2])
        for p, end, _ in ends:
            room = self.new.setdefault(p, bytearray())
            room.extend(bytes(end - self.end(p) - len(room)))
            if not room:
                del self.new[p]

    def point(self, page, off, target, writes):
        """Points the pointer at (page, off) to target = (page, offset)."""
        writes.append((self.pak.pages[page][0] + off, struct.pack('<Q', target[1])))
        writes.append((self.pak.fixup_at[(page, off)] + 2, bytes([target[0]])))

    def finish(self):
        writes, inserts, shift = [], [], 0
        for p, (off, size) in enumerate(self.pak.pages):
            entry = self.pak.page_table + p * 12
            if shift:
                writes.append((entry, struct.pack('<I', off + shift)))
            if p in self.new:
                size = self.end(p) + len(self.new[p])
                writes.append((entry + 4, struct.pack('<I', size)))
                writes.append((off + 0x0C, struct.pack('<I', size)))
                inserts.append((off + self.end(p), bytes(self.new[p])))
                shift += len(self.new[p])
        return writes, inserts


def same_geometry(a, b):
    """Two paks with the same meshes (the dirty versions of an outfit): edits of one fit the other."""
    np, _ = _np()
    return len(a) == len(b) and all(
        x.vertices == y.vertices and x.indices == y.indices and np.array_equal(x.streams[SEM_POS], y.streams[SEM_POS])
        for x, y in zip(a, b))


def add_model_to_mod(model, args, manifest):
    np, _ = _np()
    objects = read_glb(model)
    folder = os.path.dirname(os.path.abspath(args.pak))
    groups = {os.path.abspath(p): {} for p in args.with_pak}   # (nothing of these in the file: all of it goes)
    for name, obj in objects.items():
        parts = name.split('.')      # <pak>.<material>.<submesh>, as export-mesh names them
        path = os.path.join(folder, parts[0] + '.pak')
        if len(parts) >= 3 and parts[2].isdigit() and os.path.isfile(path):
            groups.setdefault(path, {})[int(parts[2])] = (name, obj)
        else:
            print(f'  ! {name}: not an object made by export-mesh, ignored (objects must keep their names)')
    os.makedirs(os.path.join(args.mod, 'meshes'), exist_ok=True)
    stem = safe_name(os.path.basename(model))
    entries, only = 0, chosen_pieces(args)
    for path, subs in sorted(groups.items()):
        base = os.path.splitext(os.path.basename(path))[0]
        pak = Pak(path)
        meshes = read_submeshes(pak)
        sk = find_skeleton(pak)
        names = sk.names if sk else []
        arrays, parts, touched = {}, {}, set()
        if base in only:
            scope = {m.lod for m in meshes if m.piece in only[base] and not m.far}
        else:
            scope = {meshes[i].lod for i in subs if i < len(meshes)} or {m.lod for m in meshes if not m.far}
        for i, m in enumerate(meshes):
            if 'shadowblocker' in m.material:
                continue
            change = None
            if i in subs:
                change = mesh_change(m, subs[i][1], subs[i][0], names)
            elif m.lod in scope and not args.keep_missing and not {base, f'{base}.{i}'} & set(args.keep):
                change = removed_mesh(m)
                print(f'  {base}.{m.short.replace(":default", "")}.{i}: not in the file: removed')
            if change:
                arrays.update({f'{i}_{k}': a for k, a in change['arrays'].items()})
                touched.add(m.lod)
            parts.setdefault(m.lod, []).append((m, change))
        if not arrays:
            continue
        for m in meshes:
            if 'shadowblocker' in m.material and m.lod in touched:
                res = shadow_change(m, parts[m.lod])
                if res:
                    arrays.update({f'{m.index}_{k}': a for k, a in res[0].items()})
                    print(f'  {base} shadow mesh: {res[1]}')
        # The simpler versions still show the unedited model: they are switched off, so the edit is used at any distance.
        pieces = read_pieces(pak)
        stems = {re.sub(r'-lod\d+$', '', pieces[k][0]) for k in touched if k in pieces and not pieces[k][1]}
        far = sorted(k for k, (n, is_far, _) in pieces.items() if is_far and re.sub(r'-lod\d+$', '', n) in stems)
        if far:
            print(f'  {base}: used at every distance (instead of {", ".join(pieces[k][0] for k in far)})')
        targets = [path]
        for f in sorted(os.listdir(folder)):
            if f.startswith(base + '-') and f.endswith('.pak'):
                other = Pak(os.path.join(folder, f))
                if other.items_of('GEOMETRY_1') and same_geometry(meshes, read_submeshes(other)):
                    targets.append(os.path.join(folder, f))
        if len(targets) > 1:
            print(f'  {base}: also applied to ' + ', '.join(os.path.basename(t)[:-4] for t in targets[1:]) + ' (same geometry)')
        dest = f'meshes/{stem}.{base}.npz'
        np.savez_compressed(os.path.join(args.mod, *dest.split('/')), **arrays)
        rels = [game_root_of(t)[1] for t in targets]
        manifest['meshes'] = [e for e in manifest.get('meshes', []) if e['paks'][0] != rels[0]]
        manifest['meshes'].append({'data': dest, 'paks': rels, 'vertices': [m.vertices for m in meshes], 'far': far})
        entries += 1
    if not entries:
        sys.exit(f'{model}: nothing differs from the game model')


def write_meshes(pak, meshes, arrays, removed, growers, key, out):
    """The changes of one pak's meshes, added to `out`; (changed in place, rebuilt)."""
    np, _ = _np()
    edited = rebuilt = 0
    for m in meshes:
        def get(k):
            return arrays.get(f'{m.index}_{k}')
        rec = pak.pages[m.record[0]][0] + m.record[1]
        if m.index in removed:             # (its arrays are given away: 3 vertices and one empty triangle stay)
            ip, io_ = pak.ptr(m.record[0], m.record[1] + 0x40)
            out.append((pak.pages[ip][0] + io_, bytes(6)))
            out.append((rec + 0x20, struct.pack('<II', 3, 3)))
            for page, e in m.stream_entry.values():
                out.append((pak.pages[page][0] + e + 4, struct.pack('<I', 3 * u16(pak.page_data[page], e + 2))))
            if m.skin:
                page, e = m.skin_record
                out.append((pak.pages[page][0] + e + 4, struct.pack('<I', int(m.skin[0][:3].sum()))))
            edited += 1
            continue
        if get('v_tris') is not None:
            g = growers.setdefault(key, PakGrower(pak))
            count = len(get(f'v_{SEM_POS}'))
            for sem, (page, e) in m.stream_entry.items():
                _at, dtype, _comps = m.stream_at[sem]
                data = get(f'v_{sem}')
                if data is None:           # (a shadow mesh with more than positions, or a mod of an older version)
                    data = np.repeat(np.median(m.streams[sem], axis=0, keepdims=True), count, 0)
                data = data.astype(dtype).tobytes()
                g.point(page, e + 0x10, g.alloc(data, out), out)
                out.append((pak.pages[page][0] + e + 4, struct.pack('<I', len(data))))
            g.point(m.record[0], m.record[1] + 0x40, g.alloc(get('v_tris').tobytes(), out), out)
            out.append((rec + 0x20, struct.pack('<II', count, len(get('v_tris')))))
            if m.skin:
                page, e = m.skin_record
                counts = get('v_counts')
                starts = np.cumsum(counts.astype(np.int64)) - counts
                for k, a in enumerate((counts, starts.astype('<u2'), get('v_joints'), get('v_weights'))):
                    g.point(page, e + 8 + k * 8, g.alloc(a.tobytes(), out), out)
                out.append((pak.pages[page][0] + e + 4, struct.pack('<I', int(counts.sum()))))
            rebuilt += 1
            continue
        if get('tris') is not None:
            ip, io_ = pak.ptr(m.record[0], m.record[1] + 0x40)
            out.append((pak.pages[ip][0] + io_, get('tris').tobytes()))
            edited += 1
        if get('ids') is None:
            continue
        edited += get('tris') is None
        ids, pos, nrm = get('ids'), get('pos'), get('nrm')
        new = {SEM_POS: pos}
        n4 = m.streams[SEM_NORMAL][ids].copy()
        n4[:, :3] = nrm
        new[SEM_NORMAL] = n4
        if SEM_TANGENT in m.streams:       # the old tangent laid onto the new surface
            t = m.streams[SEM_TANGENT][ids].copy()
            flat = t[:, :3] - nrm * (t[:, :3] * nrm).sum(1, keepdims=True)
            length = np.linalg.norm(flat, axis=1, keepdims=True)
            t[:, :3] = np.where(length > 1e-3, flat / np.maximum(length, 1e-9), t[:, :3])
            new[SEM_TANGENT] = t
        runs = np.split(np.arange(len(ids)), np.nonzero(np.diff(ids.astype(np.int64)) != 1)[0] + 1)
        for sem, values in new.items():
            at, dtype, comps = m.stream_at[sem]
            values = values.astype(dtype)
            size = np.dtype(dtype).itemsize * comps
            for run in runs:
                out.append((at + int(ids[run[0]]) * size, values[run].tobytes()))
    return edited, rebuilt


def plan_mesh_writes(game, mod, entry, writes, growers):
    np, _ = _np()
    with np.load(os.path.join(mod, *entry['data'].split('/'))) as z:
        arrays = {k: z[k] for k in z.files}
    for rel in entry['paks']:
        key = os.path.join(*rel.split('/'))
        pak = growers[key].pak if key in growers else Pak(os.path.join(game, key))
        meshes = read_submeshes(pak)
        if [m.vertices for m in meshes] != entry['vertices']:
            print(f'  ! {rel}: not the model this mod was made for: skipped')
            continue
        out = writes.setdefault(key, [])
        edited = rebuilt = 0
        pieces, off = read_pieces(pak), set()
        for k in entry.get('far', []):
            if k in pieces:
                page, at = pieces[k][2]
                off.add(struct.unpack_from('<f', pak.page_data[page], at + 0x38)[0])
                out.append((pak.pages[page][0] + at + 0x38, struct.pack('<f', NEVER)))
        for page, at, name in pak.items_of('TAG_FLOAT') if off else []:        # (the same distances, as named values)
            if name == 'lod_distance' and struct.unpack_from('<f', pak.page_data[page], at + 0x20)[0] in off - {0.0}:
                out.append((pak.pages[page][0] + at + 0x20, struct.pack('<f', NEVER)))
        given = {k.split('_', 1)[0] for k in arrays if k.endswith('_v_tris')}
        fresh = {m.index for m in meshes if str(m.index) in given}
        empty = {m.index for m in meshes if m.vertices > 3 and m.indices > 3 and f'{m.index}_tris' in arrays and
                 f'{m.index}_ids' not in arrays and not arrays[f'{m.index}_tris'].any()}
        before = len(out), {p: bytearray(b) for p, b in growers[key].new.items()} if key in growers else {}
        for reuse in (False, True):            # (in a full file the room of what the mod replaces is used)
            removed = empty if reuse else set()
            edited = rebuilt = 0
            if reuse:
                del out[before[0]:]
                g = growers.setdefault(key, PakGrower(pak))
                g.new = before[1]
                g.free += unused_room(pak, meshes, fresh - g.reused, removed - g.reused)
                g.reused |= fresh | removed
            try:
                if reuse:
                    g.asked = []
                    write_meshes(pak, meshes, arrays, removed, growers, key, [])
                    g.arrange()
                edited, rebuilt = write_meshes(pak, meshes, arrays, removed, growers, key, out)
                break
            except NoRoom as e:
                if reuse:
                    sys.exit(f'{pak.path}: this model has no room for {e} more bytes in one piece. Fewer vertices fit: '
                             'Decimate the new character in Blender, or remove more of the game\'s model.')
        print(f'  {os.path.basename(rel)}: {edited} meshes changed in place, {rebuilt} rebuilt')


# ---- commands --------------------------------------------------------------------------------------------------

def submeshes(pak):
    """(lod, name, material, vertices, indices, streams) from GEOMETRY_1."""
    out = []
    for page, off, _ in pak.items_of('GEOMETRY_1'):
        d = off + 0x20
        b = pak.page_data[page]
        count = u32(b, d + 0x08)
        arr = pak.ptr(page, d + 0x10)
        if not arr:
            continue
        ap, ao = arr
        for i in range(count):
            e = ao + i * 0x88
            eb = pak.page_data[ap]
            name_p, mat_p = pak.ptr(ap, e + 0x08), pak.ptr(ap, e + 0x48)
            name = pak.cstr(*name_p) if name_p else '?'
            mat = pak.cstr(*mat_p) if mat_p else '?'
            parts = mat.split(',')
            mat = parts[0] + (f' ({parts[2]})' if len(parts) > 2 and parts[2] != 'prime-shader.fx' else '')
            lod = name.split('.')[1] if name.count('.') >= 2 else ''
            out.append((lod, name, mat, u32(eb, e + 0x20), u32(eb, e + 0x24), u32(eb, e + 0x28)))
    return out


def cmd_list(args):
    pak = Pak(args.pak)
    kinds = {}
    for _, _, t, _ in pak.items:
        kinds[t] = kinds.get(t, 0) + 1
    print(f'{os.path.basename(args.pak)}: pak {pak.version:#x}, {len(pak.pages)} pages, {len(pak.items)} items, '
          f'{pak.data_size} bytes of GPU data')
    print('  ' + ', '.join(f'{k} {v}' for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))
    pieces = read_pieces(pak)
    meshes = submeshes(pak)
    print(f'\nMeshes: {len(meshes)} submeshes')
    for k, (name, far, _) in sorted(pieces.items()):
        print(f'  Prototype{k}: {name}' + ('  (for further away)' if far else ''))
    print(f'  {"#":>3} {"lod":<11} {"verts":>6} {"tris":>6} {"str":>3}  material')
    for i, (lod, name, mat, nv, ni, ns) in enumerate(meshes):
        print(f'  {i:>3} {lod:<11} {nv:>6} {ni // 3:>6} {ns:>3}  {mat}   [{name.rsplit(".", 1)[-1]}]')
    streams = Streams(args.pak)
    texs = [Texture(pak, p, o) for p, o, _ in pak.items_of('VRAM_DESC')]
    print(f'\nTextures: {len(texs)}' + ('' if streams.dirs else '  (no texturedict folder found: resident mips only)'))
    print(f'  {"#":>3} {"format":<15} {"in pak":>11} {"full size":>11} {"dict":<9} path')
    for i, t in enumerate(texs):
        full, dname = streams.find(t) if streams.dirs else (None, None)
        fs = f'{full.width}x{full.height}' if full else '-'
        print(f'  {i:>3} {t.fmt_name:<15} {t.width:>5}x{t.height:<5} {fs:>11} {dname or "-":<9} {t.art_path}'
              + ('  [cube]' if t.faces == 6 else ''))


def safe_name(path):
    base = path.rsplit('/', 1)[-1]
    base = base.rsplit('.', 1)[0] if '.' in base else base
    return ''.join(c if c.isalnum() or c in '-_.' else '_' for c in base)


def cmd_export_tex(args):
    pak = Pak(args.pak)
    streams = Streams(args.pak)
    out = args.out or os.path.splitext(os.path.basename(args.pak))[0] + '_textures'
    os.makedirs(out, exist_ok=True)
    texs = [Texture(pak, p, o) for p, o, _ in pak.items_of('VRAM_DESC')]
    if args.name:
        texs = [t for t in texs if args.name.lower() in t.art_path.lower()]
    if not texs:
        print('No texture matches.'); return 1
    Image = None
    if args.png:
        try:
            from PIL import Image  # noqa: F811
        except ImportError:
            print('PNG output needs Pillow (pip install pillow); writing DDS only.')
    seen, used = set(), set()
    for t in texs:
        if t.key in seen:
            continue
        seen.add(t.key)
        src, dname = (None, None) if args.resident else streams.find(t)
        use = src or t
        if use.faces != 1:
            print(f'  skip {t.art_path}: cube map (not supported yet)'); continue
        try:
            linear, levels = detile(use, use.read())
        except ValueError as e:
            print(f'  skip {t.art_path}: {e}'); continue
        name = safe_name(t.art_path)
        if name in used:  # two textures from the same source file name (different cooks): add the hash
            name += '_' + t.key.rsplit('/', 1)[-1]
        used.add(name)
        dds = os.path.join(out, name + '.dds')
        with open(dds, 'wb') as f:
            f.write(dds_bytes(use, linear, levels))
        note = f'{use.width}x{use.height} {use.fmt_name}, {levels} mips, ' + (f'from {dname} dictionary' if src else 'resident copy')
        if Image is not None and use.faces == 1:
            try:
                png_src = dds_bytes(use, linear, levels)
                lin = {72: 71, 75: 74, 78: 77, 99: 98, 29: 28, 91: 87}.get(use.fmt)
                if lin:  # Pillow knows only the UNORM names: same bytes, the sRGB flag dropped for the PNG
                    png_src = png_src[:128] + struct.pack('<I', lin) + png_src[132:]
                with Image.open(io.BytesIO(png_src)) as im:
                    im.load()
                    im.save(os.path.join(out, name + '.png'))
                note += ', +png'
            except Exception as e:  # Pillow lacks some formats (BC6H)
                note += f', no png ({e})'
        print(f'  {name}.dds  {note}')
    print(f'Written to {os.path.abspath(out)}')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='ucmt', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list', help='list the meshes and textures of an actor pak')
    p.add_argument('pak')
    p.set_defaults(func=cmd_list)
    p = sub.add_parser('export-tex', help='export textures as DDS (and PNG)')
    p.add_argument('pak')
    p.add_argument('-o', '--out', help='output folder (default: <pak name>_textures)')
    p.add_argument('--name', help='only textures whose path contains this')
    p.add_argument('--png', action='store_true', help='also write PNG (needs Pillow)')
    p.add_argument('--resident', action='store_true', help="the pak's own small mips, not the streamed full size")
    p.set_defaults(func=cmd_export_tex)
    p = sub.add_parser('export-mesh', help='export a model with its skeleton and textures to .glb (Blender)')
    p.add_argument('pak', help='the model')
    p.add_argument('--with', dest='with_pak', action='append', default=[], metavar='PAK',
                   help='another model put on the same rig (a cloth jacket, ...); can be repeated')
    p.add_argument('-o', '--out', help='output file (default: <pak name>.glb)')
    p.add_argument('--lod', default='0', choices=('0', 'all'), help='all: also the simpler versions for further away')
    p.add_argument('--piece', action='append', default=[], metavar='PAK:PIECE',
                   help='only these pieces of a model that holds several (see list); can be repeated')
    p.add_argument('--tex-size', type=int, default=2048, help='largest embedded texture (default 2048)')
    p.add_argument('--no-tex', action='store_true', help='no textures')
    p.add_argument('--shadow', action='store_true', help='also the invisible shadow meshes')
    p.set_defaults(func=cmd_export_mesh)
    p = sub.add_parser('make-mod', help='make (or add to) a mod folder from edited images and models')
    p.add_argument('mod', help='mod folder (created; mod.json + textures/)')
    p.add_argument('--pak', required=True, help='the actor pak the textures were exported from')
    p.add_argument('images', nargs='+', help='edited PNGs (named as export-tex wrote them, or <texture name>=<file>) and .glb models')
    p.add_argument('--with', dest='with_pak', action='append', default=[], metavar='PAK',
                   help='another model this edit covers (as in export-mesh); without objects in the .glb it is removed')
    p.add_argument('--piece', action='append', default=[], metavar='PAK:PIECE',
                   help='the pieces the .glb was exported with, if it was not all of them')
    p.add_argument('--keep', action='append', default=[], metavar='PAK[.NUMBER]',
                   help='like --keep-missing, for one model or one of its objects; can be repeated')
    p.add_argument('--keep-missing', action='store_true', help='objects missing from the .glb stay as they are '
                   '(default: they are removed from the model)')
    p.set_defaults(func=cmd_make_mod)
    p = sub.add_parser('pack', help='pack mods into one .ucmod file the game loads (BB_MOD_PATCHES)')
    p.add_argument('--game', required=True, help='the game folder (with eboot.bin)')
    p.add_argument('-o', '--out', required=True, help='the .ucmod file to write')
    p.add_argument('mods', nargs='+', help='mod folders, applied in order')
    p.set_defaults(func=cmd_pack)
    p = sub.add_parser('mount', help='make or update a second game folder with mods applied, for a port that cannot load '
                                     '.ucmod files (originals untouched)')
    p.add_argument('--game', default='', help='the game folder (with eboot.bin)')
    p.add_argument('--out', required=True, help='the second game folder: a new or empty one, or an earlier one')
    p.add_argument('--remove', action='store_true', help='delete the second game folder instead')
    p.add_argument('mods', nargs='*', help='.ucmod files or mod folders, applied in order')
    p.set_defaults(func=cmd_mount)
    args = ap.parse_args(argv)
    return args.func(args) or 0


if __name__ == '__main__':
    sys.exit(main())
