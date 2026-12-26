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

    @property
    def data_crc(self):
        import zlib
        return zlib.crc32(self.read())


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


def encode_bgra(rgba):
    return rgba[..., [2, 1, 0, 3]].tobytes()


def encoder(fmt):
    return {71: encode_bc1, 72: encode_bc1, 77: encode_bc3, 78: encode_bc3, 80: encode_bc4, 83: encode_bc5, 87: encode_bgra,
            91: encode_bgra}.get(fmt)


WRITABLE = {name for fmt, (name, _) in {**DXGI, **DXGI_UNCOMPRESSED}.items() if encoder(fmt)}


def encode_chain(image_path, desc):
    """All mips of the full texture `desc`, encoded (linear, per level), from an image of the same size."""
    np, Image = _np()
    encode = encoder(desc.fmt)
    if not encode:
        raise ValueError(f'importing {desc.fmt_name} is not supported yet (only BC1, BC3, BC4, BC5 and BGRA)')
    im = Image.open(image_path).convert('RGBA' if encode in (encode_bc3, encode_bgra) else 'RGB')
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


def has_alpha(path):
    _, Image = _np()
    with Image.open(path) as im:
        return 'A' in im.getbands() or 'transparency' in im.info


def with_alpha_of(path, tex):
    """The image with the transparency of a game texture."""
    _, Image = _np()
    im = Image.open(path).convert('RGB')
    im.putalpha(texture_image(tex, 16384).convert('RGBA').getchannel('A').resize(im.size, Image.LANCZOS))
    return im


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
        name, _, number = stem.rpartition('_')             # (<name>_<hash>: one of several textures with that name)
        exact = next((k for k in texs.get(name, {}) if k.rsplit('/', 1)[-1] == number), None)
        if exact:
            t, rels = texs[name][exact]
            stem = stem if len(texs[name]) > 1 else name
        elif stem in texs:
            t, rels = next(iter(texs[stem].values()))
        else:
            sys.exit(f'{img}: no texture named {stem} in {base} or its variants (names as export-tex writes them)')
        dest = os.path.join('textures', stem + os.path.splitext(img)[1].lower())
        if encoder(t.fmt) in (encode_bc3, encode_bgra) and not has_alpha(img):
            dest = os.path.splitext(dest)[0] + '.png'
            path = os.path.join(folder, rels[0].rsplit('/', 1)[-1])
            with_alpha_of(img, Streams(path).find(t)[0] or t).save(os.path.join(args.mod, dest))
            print(f'  {stem}: your image has no transparency, the game\'s own is kept')
        elif os.path.abspath(img) != os.path.abspath(os.path.join(args.mod, dest)):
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


def piece_number(name):
    """...Prototype3.Submesh0..., or in some paks mp_hero_elena_divesuit_Prototype3_Submesh0: 3."""
    found = re.search(r'(?:^|[._])Prototype(\d+)(?=[._]|$)', name)
    return int(found[1]) if found else 0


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
        self.lod = piece_number(self.name)                                     # (the number of its piece in the pak)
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
        found[piece_number(pak.cstr(*ref) if ref else '')] = (name, (page, off))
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
            if len(pieces) == 1 and m.lod not in pieces:       # (elena-variation: the two numbers differ)
                m.lod = next(iter(pieces))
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
            before, base = '', True    # (one block per layer of the material, each sorted by name: the first is the base)
            for k in range(u32(b, m + 0x30) if par else 0):
                e = par[1] + k * 24
                name, val = pak.ptr(par[0], e), pak.ptr(par[0], e + 8)
                n = u32(pak.page_data[par[0]], e + 16)
                if not name:
                    continue
                text = pak.cstr(*name)
                base, before = base and text.lower() > before, text.lower()
                if val and 1 <= n <= 4 and (base or text not in ('g_colorBrightness1', 'g_colorTint1')):
                    mat['params'].setdefault(text, list(struct.unpack_from(f'<{n}f', pak.page_data[val[0]], val[1])))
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


def cloth_offset(body, cloth):
    """How far hair and clothes that move as cloth stand from where the game shows them: their joints follow the body's joints of
    the same name (headb_hair_cloth_fma: headb), which can sit elsewhere than in the file."""
    np, _ = _np()
    here, found = {n: i for i, n in enumerate(body.names)}, {}
    for i, name in enumerate(cloth.names):
        parts = name.split('_')
        same = next((n for n in ('_'.join(parts[:k]) for k in range(len(parts), 0, -1)) if n in here), None)
        if same and same != 'root':
            found.setdefault(same, body.bind[here[same]][:3, 3] - cloth.bind[i][:3, 3])
    if not found:
        return np.zeros(3)
    move = found['headb'] if 'headb' in found else np.median(np.array(list(found.values())), axis=0)
    return move if np.abs(move).max() > 2e-3 else np.zeros(3)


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
            obj['skin'] = node['skin']
        obj['moved_object'] = any(k in node for k in ('translation', 'rotation', 'scale', 'matrix'))
        out[node['name']] = obj
    return out


def glb_rigs(path):
    """The skeletons of a .glb: [names, parents, bind], as a Rig has them."""
    np, _ = _np()
    with open(path, 'rb') as f:
        data = f.read()
    n = u32(data, 12)
    doc, blob, out = json.loads(data[20:20 + n]), data[28 + n:], []
    above = {c: i for i, node in enumerate(doc['nodes']) for c in node.get('children', [])}
    for skin in doc.get('skins', []):
        a = doc['accessors'][skin['inverseBindMatrices']]
        v = doc['bufferViews'][a['bufferView']]
        inv = np.frombuffer(blob, '<f4', a['count'] * 16, v.get('byteOffset', 0) + a.get('byteOffset', 0)).reshape(-1, 4, 4)
        rig, place = Rig(None), {j: k for k, j in enumerate(skin['joints'])}
        rig.names = [doc['nodes'][j].get('name', '') for j in skin['joints']]
        rig.bind = list(np.linalg.inv(inv.transpose(0, 2, 1).astype(np.float64)))
        for j in skin['joints']:
            p = above.get(j)
            while p is not None and p not in place:
                p = above.get(p)
            rig.parents.append(place[p] if p is not None else -1)
        out.append(rig)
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
    elif obj.get('fresh'):             # (made by cmd_swap)
        raw = np.full(count, -1.0)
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
        if sem not in row and sem in obj.get('extra', {}):
            row[sem] = obj['extra'][sem][use].astype(np.float64)
        elif sem not in row:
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


class NoRoomLeft(SystemExit):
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


def add_model_to_mod(model, args, manifest, objects=None):
    np, _ = _np()
    fresh, objects = objects is not None, objects or read_glb(model)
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
        rels = [game_root_of(t)[1] for t in targets]
        had = next((e for e in manifest.get('meshes', []) if e['paks'][0] == rels[0]), None) if fresh else None
        if had:                        # (another character of this swap shares the file: its other pieces stay as they were made)
            with np.load(os.path.join(args.mod, *had['data'].split('/'))) as z:
                again = {k.split('_', 1)[0] for k in arrays}
                arrays.update({k: z[k] for k in z.files if k.split('_', 1)[0] not in again})
            far = sorted(set(far) | set(had.get('far', [])))
        dest = f'meshes/{stem}.{base}.npz'
        np.savez_compressed(os.path.join(args.mod, *dest.split('/')), **arrays)
        manifest['meshes'] = [e for e in manifest.get('meshes', []) if e['paks'][0] != rels[0]]
        manifest['meshes'].append({'data': dest, 'paks': rels, 'vertices': [m.vertices for m in meshes], 'far': far})
        entries += 1
    if not entries and len(getattr(args, 'images', [])) > 1:
        print('  The shape is the game\'s own; only the textures are new')
        return
    if not entries:
        sys.exit(f'{os.path.basename(model)}: nothing in it differs from the game model it was saved from ({", ".join(sorted(os.path.splitext(os.path.basename(p))[0] for p in groups))}).\n'
                 'To show this character instead of another one, choose it in the app and click “Use instead of…”.\nFor an edited file: '
                 'File > Use a .glb instead of…')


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
                    raise NoRoomLeft(f'{pak.path}: this model has no room for {e} more bytes in one piece. Fewer vertices fit: '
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


# ---- one character of the game instead of another ---------------------------------------------------------------
# No Blender needed: the meshes of one character are moved onto the joints of the other and put into its objects, each into
# the one that suits it best (hair into hair, skin into skin). Where several textures must share one, they become an atlas.

SPEC_SLOTS = ('Mask4Map', 'g_tSpecMaskMap')
SLOT_KINDS = {**{s: 'color' for s in COLOR_SLOTS}, **{s: 'normal' for s in NORMAL_SLOTS}, **{s: 'alpha' for s in ALPHA_SLOTS},
              **{s: 'spec' for s in SPEC_SLOTS}, 'ExponentMap': 'exponent', 'AmbientOcclusionMap': 'ao'}
NEUTRAL = {'color': (128, 128, 128), 'normal': (128, 128, 255), 'alpha': (255,) * 3, 'spec': (40,) * 3, 'exponent': (90,) * 3,
           'ao': (255,) * 3}
MATERIAL_KINDS = (('lash', r'lash|brow'), ('hair', r'hair|beard|ponytail|fur'), ('mouth', r'teeth|tooth|tongue|gum|mouth'),
                  ('eyes', r'(^|[^a-z])eye'), ('skin', r'skin|head|face|arms|hands?([^a-z]|$)'))
BODY = ('pelvis', 'headb', 'l_knee', 'r_knee', 'l_elbow', 'r_elbow')
CHAIN = {'pelvis': 'spinea', 'spinea': 'spineb', 'spineb': 'spinec', 'spinec': 'spined', 'spined': 'neck', 'neck': 'headb',
         **{f'{g}_{a}': f'{g}_{b}' for g in 'lr' for a, b in (
             ('clavicle', 'shoulder'), ('shoulder', 'elbow'), ('elbow', 'wrist'), ('upper_leg', 'knee'), ('knee', 'ankle'),
             *((f + i, f + j) for f in ('thumb', 'index', 'middle', 'ring', 'pinky') for i, j in ('ab', 'bc')))}}
MAIN_JOINTS = set(CHAIN) | set(CHAIN.values()) | {f'{g}_ball' for g in 'lr'}
TORSO = {'pelvis', 'spinea', 'spineb', 'spinec', 'spined', 'neck', 'l_clavicle', 'r_clavicle'}


class Part:
    """One mesh of a character with its textures."""

    def __init__(self, m, base, material, textures, skeleton):
        np, _ = _np()
        self.m, self.base, self.material, self.skeleton = m, base, material, skeleton
        self.own, self.label = {}, ''  # pictures from a .glb instead of the game's; the name of a material that is not the game's
        self.slots = {}                # kind -> Texture (the first slot of a kind)
        for slot, path in material['textures']:
            t = textures.get(path[:-4] if path.endswith('.ndb') else path)
            if t is not None and slot in SLOT_KINDS:
                self.slots.setdefault(SLOT_KINDS[slot], t)
        words = m.short.lower() + ' ' + ' '.join(safe_name(t.art_path).lower() for k, t in self.slots.items() if k == 'color')
        self.kind = next((k for k, r in MATERIAL_KINDS if re.search(r, words)), 'other')
        self.texture = self.slots['color'].key if 'color' in self.slots else (self.slots['alpha'].key if 'alpha' in self.slots
                                                                             else m.material)
        a, b, c = (m.streams[SEM_POS][m.tris.reshape(-1, 3)[:, k]].astype(np.float64) for k in range(3))
        self.area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)
        self.name = f'{base}.{m.short.replace(":default", "").replace(":", "-")}.{m.index}'
        p = material['params']
        self.gain = np.array((p.get('g_colorTint1') or [1, 1, 1])[:3]) * (p.get('g_colorBrightness1') or [1])[0]

    @property
    def uv(self):
        return self.m.streams.get(SEM_UV, self.m.streams.get(SEM_UV2))


def character_parts(paths, only, level=0):
    """[Part] of the pieces shown up close, one joint list of all their skeletons, and whether there is a simpler version.
    level: 1, 2, ... = the versions made for further away, as far as there are any."""
    np, _ = _np()
    out, rig, simpler = [], Rig(None), False
    files = [(path, pak, find_skeleton(pak)) for path, pak in ((p, Pak(p)) for p in paths)]
    body = next((sk for _, _, sk in files if sk and 'pelvis' in sk.names), None)
    for path, pak, sk in sorted(files, key=lambda f: f[2] is not None and 'pelvis' not in f[2].names):      # (cloth last)
        base = os.path.splitext(os.path.basename(path))[0]
        if sk is None:
            continue
        offset = cloth_offset(body, sk) if body and 'pelvis' not in sk.names else np.zeros(3)
        sk.bind[:, :3, 3] += offset
        first, textures, materials = rig.add(sk), {}, read_materials(pak)
        for p, o, _ in pak.items_of('VRAM_DESC'):
            t = Texture(pak, p, o)
            textures[t.key] = t
        shown = {}                     # piece -> the version of it to use
        versions = [n for n, _, _ in read_pieces(pak).values()]
        for name, far, _ in read_pieces(pak).values():
            if far or base in only and name not in only[base]:
                continue
            stem = re.sub(r'-lod\d+$', '', name)
            steps = [name] + sorted((n for n in versions if n != name and re.fullmatch(re.escape(stem) + r'-lod\d+', n)),
                                    key=lambda n: int(n.rsplit('lod', 1)[1]))
            simpler |= level + 1 < len(steps)
            shown[steps[min(level, len(steps) - 1)]] = True
        for m in read_submeshes(pak):
            if m.piece not in shown or 'shadowblocker' in m.material or not m.skin or not m.indices:
                continue
            part = Part(m, base, materials.get(m.material, {'textures': [], 'params': {}}), textures, sk)
            part.first, part.offset = first, offset
            out.append(part)
    return out, rig, simpler


class EditedMesh:
    """An object of a .glb in the shape of a Submesh. m: the game's mesh whose material it has."""

    def __init__(self, m, obj, pick, uv=0, new=False):
        np, _ = _np()
        tris = obj['tris'][pick[obj['tris'][:, 0]]]
        use, tris = np.unique(tris, return_inverse=True)
        self.tris = tris.reshape(-1).astype(np.int64)
        self.vertices, self.indices = len(use), len(self.tris)
        self.material, self.short, self.index, self.piece = m.material, m.short, m.index, m.piece
        N = obj['NORMAL'][use].astype(np.float64)
        self.streams = {SEM_POS: obj['POSITION'][use], SEM_NORMAL: N / np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)}
        first = obj.get(f'TEXCOORD_{uv}', obj.get('TEXCOORD_0'))
        if first is not None:
            self.streams[SEM_UV] = first[use, :2]
            if SEM_UV in m.streams and SEM_UV2 in m.streams:
                self.streams[SEM_UV2] = (first if new else obj.get('TEXCOORD_1', first))[use, :2]
        J, W = [], []
        for k in sorted(k for k in obj if k.startswith('JOINTS_')):
            w = obj['WEIGHTS_' + k[7:]][use]
            W.append(w.astype(np.float64) / (1 if w.dtype.kind == 'f' else np.iinfo(w.dtype).max))
            J.append(obj[k][use].astype(np.int64))
        J, W = np.concatenate(J, 1), np.concatenate(W, 1)
        on = W > 1e-4
        on[~on.any(1), 0] = True
        W = np.where(on, np.maximum(W, 1e-4), 0)
        self.skin = on.sum(1), J[on], W[on]


class GlbLooks:
    """The materials of a .glb: which picture each has, on which UV map."""

    def __init__(self, path):
        with open(path, 'rb') as f:
            data = f.read()
        n = u32(data, 12)
        self.doc, self.blob, self.names = json.loads(data[20:20 + n]), data[28 + n:], {}
        for m in self.doc.get('materials', []):
            self.names.setdefault(m.get('name', '?'), m)

    def image(self, ref):
        _, Image = _np()
        tex = self.doc['textures'][ref['index']]
        source = tex.get('source', next((e['source'] for e in tex.get('extensions', {}).values() if 'source' in e), None))
        im = self.doc['images'][source] if source is not None else {}
        if 'bufferView' not in im:
            return None
        v = self.doc['bufferViews'][im['bufferView']]
        start = v.get('byteOffset', 0)
        try:
            out = Image.open(io.BytesIO(self.blob[start:start + v['byteLength']]))
            out.load()
        except OSError:
            return None
        return out.convert('RGBA' if 'A' in out.getbands() or 'transparency' in out.info else 'RGB')

    def color(self, name):
        """(image or None, the factor it is multiplied with, number of the UV map)"""
        m = self.names.get(name, {})
        p = m.get('pbrMetallicRoughness', {})
        ref = p.get('baseColorTexture')
        return self.image(ref) if ref else None, p.get('baseColorFactor', [1, 1, 1, 1])[:3], uv_number(ref)

    def normal(self, name):
        """Turned to the game's way (green down)."""
        _, Image = _np()
        ref = self.names.get(name, {}).get('normalTexture')
        im = self.image(ref) if ref else None
        if im is None:
            return None
        r, g, b = im.convert('RGB').split()
        return Image.merge('RGB', (r, g.point(lambda v: 255 - v), b))


def uv_number(ref):
    return ((ref or {}).get('extensions', {}).get('KHR_texture_transform', {}).get('texCoord', (ref or {}).get('texCoord', 0)))


def differs(im, game):
    """True when a picture from a .glb is not the game's any more (Blender may have saved it anew or smaller)."""
    np, Image = _np()
    if im.size != game.size:
        game = game.resize(im.size)
    d = np.abs(np.asarray(im, np.int16) - np.asarray(game, np.int16))
    d = d.max(2) if d.ndim == 3 else d
    return bool(d.mean() > 2 or (d > 40).mean() > 1e-4)


def own_pictures(looks, name, part, streams):
    """{'color', 'normal', 'alpha': image} of a game material whose pictures were changed in Blender."""
    _, Image = _np()
    out = {}

    def game(kind, size):
        t = part.slots[kind]
        return texture_image(streams.find(t)[0] or t, max(size)).convert('RGB')
    im = looks.color(name)[0]
    if im is not None and 'color' in part.slots and differs(im.convert('RGB'), game('color', im.size)):
        out['color'] = im.convert('RGB')
    if im is not None and 'alpha' in part.slots and 'A' in im.getbands():
        a = im.getchannel('A')
        if differs(a, game('alpha', im.size).getchannel('G')):
            out['alpha'] = Image.merge('RGB', (a, a, a))
    im = looks.normal(name)
    if im is not None and 'normal' in part.slots and differs(im, game('normal', im.size)):
        out['normal'] = im
    return out


def tinted(im, factor):
    """A picture times the colour of its material (glTF multiplies them in linear light); no picture: only the colour."""
    np, Image = _np()
    factor = np.clip(np.array(factor, np.float32), 0, 1)
    to_srgb = lambda a: np.where(a <= 0.0031308, a * 12.92, 1.055 * np.maximum(a, 1e-9) ** (1 / 2.4) - 0.055)
    if im is None:
        return Image.new('RGB', (16, 16), tuple(int(v * 255 + 0.5) for v in to_srgb(factor)))
    if (factor > 0.995).all():
        return im.convert('RGB')
    a = np.arange(256) / 255
    lin = np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)
    table = np.stack([to_srgb(lin * f) for f in factor])
    return im.convert('RGB').point([int(v * 255 + 0.5) for v in table.ravel()])


def simplified(mesh, share):
    """An EditedMesh with about this share of its triangles. Edges are drawn together one after the other, those first whose
    loss is seen least; what is left are vertices of the mesh as they were. Seams of the UV map and open edges stay whole."""
    import copy
    import heapq
    np, _ = _np()
    P = mesh.streams[SEM_POS].astype(np.float64)
    _, at = np.unique(np.round(P * 20000).astype(np.int64), axis=0, return_inverse=True)      # (one place, several UVs)
    at = at.reshape(-1).tolist()
    count = max(at) + 1
    pos = np.zeros((count, 3))
    pos[at] = P
    faces = [tuple(t) for t in mesh.tris.reshape(-1, 3).tolist() if len({at[t[0]], at[t[1]], at[t[2]]}) == 3]
    goal = max(int(len(mesh.tris) / 3 * share), 200)
    around = [set() for _ in range(count)]         # place -> faces there
    for f, t in enumerate(faces):
        for v in t:
            around[at[v]].add(f)
    T = np.array(faces)
    A = np.array(at)[T]
    normal = np.cross(pos[A[:, 1]] - pos[A[:, 0]], pos[A[:, 2]] - pos[A[:, 0]])
    size = np.linalg.norm(normal, axis=1, keepdims=True)
    normal = normal / np.maximum(size, 1e-12)
    planes = np.concatenate([normal, -(normal * pos[A[:, 0]]).sum(1, keepdims=True)], 1)
    Q = np.zeros((count, 4, 4))
    outer = np.einsum('ni,nj->nij', planes, planes) * size[:, :, None]
    for k in range(3):
        np.add.at(Q, A[:, k], outer)
    # Edges with one face, or with another UV on the other side: a wall along them keeps their shape
    edges = {}
    for f, t in enumerate(faces):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edges.setdefault((min(at[a], at[b]), max(at[a], at[b])), []).append((f, frozenset((a, b))))
    for (a, b), of in edges.items():
        if len(of) != 2 or of[0][1] != of[1][1]:
            for f, _ in of:
                along = pos[b] - pos[a]
                wall = np.cross(along, normal[f])
                n = np.linalg.norm(wall)
                if n > 1e-12:
                    wall = np.append(wall / n, -(wall / n) @ pos[a])
                    q = np.outer(wall, wall) * (along @ along) * 4
                    Q[a] += q
                    Q[b] += q
    where = [tuple(p) for p in pos.tolist()]
    Q = [q.tolist() for q in Q]
    version, heap, alive = [0] * count, [], len(faces)
    gone = [False] * len(faces)

    def cost(a, b):                    # of moving place a to b
        x, y, z = where[b]
        v, qa, qb = (x, y, z, 1.0), Q[a], Q[b]
        return sum((qa[i][j] + qb[i][j]) * v[i] * v[j] for i in range(4) for j in range(4)) + \
            1e-9 * sum((p - q) ** 2 for p, q in zip(where[a], where[b]))

    def push(a):
        near = {at[v] for f in around[a] for v in faces[f]} - {a}
        for b in near:
            heapq.heappush(heap, (cost(a, b), a, b, version[a], version[b]))
            heapq.heappush(heap, (cost(b, a), b, a, version[b], version[a]))
    for a in range(count):
        near = {at[v] for f in around[a] for v in faces[f]} - {a}
        for b in near:
            heap.append((cost(a, b), a, b, 0, 0))
    heapq.heapify(heap)

    def cross(p, q, r):
        ux, uy, uz, vx, vy, vz = q[0] - p[0], q[1] - p[1], q[2] - p[2], r[0] - p[0], r[1] - p[1], r[2] - p[2]
        return uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    while heap and alive > goal:
        _, a, b, va, vb = heapq.heappop(heap)
        if version[a] != va or version[b] != vb:
            continue
        # every UV that a has must reach b along an edge
        to, both = {}, []
        for f in around[a]:
            here = [v for v in faces[f] if at[v] == a][0]
            there = [v for v in faces[f] if at[v] == b]
            if there:
                both.append(f)
                if to.setdefault(here, there[0]) != there[0]:
                    to = None
                    break
        if not both or to is None or any(v not in to for f in around[a] for v in faces[f] if at[v] == a):
            continue
        ring = {at[v] for f in around[a] for v in faces[f]} & {at[v] for f in around[b] for v in faces[f]}
        if len(ring - {a, b}) != len(both):        # (would fold the surface onto itself)
            continue
        bad = False
        for f in around[a]:
            if f in both:
                continue
            old = [where[at[v]] for v in faces[f]]
            new = [where[b] if at[v] == a else where[at[v]] for v in faces[f]]
            n, m = cross(*old), cross(*new)
            dot = n[0] * m[0] + n[1] * m[1] + n[2] * m[2]
            if dot <= 0.2 * ((n[0] ** 2 + n[1] ** 2 + n[2] ** 2) * (m[0] ** 2 + m[1] ** 2 + m[2] ** 2)) ** 0.5:
                bad = True
                break
        if bad:
            continue
        for f in both:
            gone[f] = True
            alive -= 1
            for v in faces[f]:
                around[at[v]].discard(f)
        for f in list(around[a]):
            faces[f] = tuple(to.get(v, v) for v in faces[f])
            around[b].add(f)
        around[a] = set()
        Q[b] = [[p + q for p, q in zip(r, s)] for r, s in zip(Q[a], Q[b])]
        version[a] += 1
        version[b] += 1
        push(b)
    left = np.array([t for f, t in enumerate(faces) if not gone[f]], np.int64)
    use, tris = np.unique(left, return_inverse=True)
    out = copy.copy(mesh)
    out.tris, out.vertices, out.indices = tris.reshape(-1).astype(np.int64), len(use), left.size
    out.streams = {k: v[use] for k, v in mesh.streams.items()}
    counts, J, W = mesh.skin
    starts = np.cumsum(counts) - counts
    pick = np.concatenate([np.arange(starts[v], starts[v] + counts[v]) for v in use])
    out.skin = counts[use], J[pick], W[pick]
    return out


def lighter(part, share, quick=False):
    """quick: only the first of its triangles, to see how much room that many need."""
    import copy
    out = copy.copy(part)
    if not quick:
        out.m = simplified(part.m, share)
        return out
    np, _ = _np()
    mesh = out.m = copy.copy(part.m)
    tris = part.m.tris.reshape(-1, 3)[:max(int(len(part.m.tris) / 3 * share), 1)]
    use, tris = np.unique(tris, return_inverse=True)
    counts, J, W = part.m.skin
    starts = np.cumsum(counts) - counts
    pick = np.concatenate([np.arange(starts[v], starts[v] + counts[v]) for v in use])
    mesh.tris, mesh.vertices, mesh.indices = tris.reshape(-1).astype(np.int64), len(use), tris.size
    mesh.streams, mesh.skin = {k: v[use] for k, v in part.m.streams.items()}, (counts[use], J[pick], W[pick])
    return out


def dense_parts(source):
    """Numbers of the parts to simplify when there is no room: new ones, and the game's own with much more in them than before."""
    return [k for k, p in enumerate(source) if p.m.vertices > 300 and (p.label or p.own or p.m.vertices > 1.3 * getattr(p, 'was', 1e9))]


_GLB_PARTS = {}                        # (the pictures are compared once, not for every outfit and level)


def glb_parts(model, folder, level=0):
    """[Part] of a .glb with objects of one or more characters of the game (<pak>.<material>.<number>, as export-mesh names them)
    and new ones joined in or added. Each may stand on its own character's skeleton or on another one's (fit_character.py).
    New materials keep their picture from the file, and so do the game's own where it was painted over.
    level: 1, 2, ... = parts that were not changed in Blender in their versions for further away.
    Also: whether there are simpler ones, and what to tell the user."""
    np, _ = _np()
    key = os.path.abspath(model), folder, os.path.getmtime(model)
    if key not in _GLB_PARTS:
        _GLB_PARTS.clear()
        _GLB_PARTS[key] = read_glb_parts(model, folder)
    out, notes = list(_GLB_PARTS[key][0]), _GLB_PARTS[key][1]
    if not out:
        sys.exit(f'{os.path.basename(model)}: no part of a character of this game in it.\n' + '\n'.join(notes))
    simpler = False
    for base in dict.fromkeys(p.base for p in out):
        path = os.path.join(folder, base + '.pak')
        near, rig, more = character_parts([path], {})
        if not more or not all(b in rig.names for b in BODY):
            continue
        less, less_rig, more = character_parts([path], {}, level)
        ways = {}
        for k, p in enumerate(out):
            twin = next((q for q in near if p.base == base and not p.own and not p.label and q.m.index == p.m.index), None)
            low = [q for q in less if twin and q.m.short == twin.m.short]
            if len(low) != 1 or sum(q.m.short == twin.m.short for q in near) != 1:
                continue
            if id(p.rig) not in ways:
                ways[id(p.rig)] = joint_moves(rig, p.rig)
            o = moved_part(twin, *ways[id(p.rig)], p.rig.names)
            if len(o['tris']) * 3 != len(p.m.tris):
                continue
            was, now = o['POSITION'][o['tris']].mean(1), p.m.streams[SEM_POS][p.m.tris].reshape(-1, 3, 3).mean(1)
            if max(np.abs(was.mean(0) - now.mean(0)).max(), np.abs(was.std(0) - now.std(0)).max()) > 2e-3:
                continue               # (moved or resized in Blender: that has to stay)
            simpler |= more
            if level:
                out[k] = low[0]
                out[k].rig = less_rig
    return out, simpler, notes


def object_name(name, meshes_of):
    """(model, material, number or None) of an object's name. Blender's own endings (.001) and lost numbers are fine."""
    bits = name.split('.')
    while len(bits) > 1 and re.fullmatch(r'0\d\d', bits[-1]) or len(bits) > 3 and re.fullmatch(r'\d{3}', bits[-1]):
        bits.pop()
    meshes = meshes_of(bits[0]) or []
    number = int(bits[2]) if len(bits) > 2 and bits[2].isdigit() and int(bits[2]) < len(meshes) else None
    return bits[0] if meshes else '', bits[1] if len(bits) > 1 else '', number


def read_glb_parts(model, folder):
    np, _ = _np()
    rigs, looks, paks, notes = glb_rigs(model), GlbLooks(model), {}, []
    plain = lambda m: m.short.replace(':default', '').replace(':', '-')
    clean = lambda m: re.sub(r'\.\d{3}$', '', m).replace(':default', '').replace(':', '-')

    def load(base):
        if base not in paks:
            path = os.path.join(folder, base + '.pak')
            paks[base] = None
            if base and os.path.isfile(path):
                pak, textures = Pak(path), {}
                for p, o, _ in pak.items_of('VRAM_DESC'):
                    t = Texture(pak, p, o)
                    textures[t.key] = t
                paks[base] = [m for m in read_submeshes(pak)], read_materials(pak), textures
        return paks[base]
    objects, found, boneless = read_glb(model), [], []
    named = {name: object_name(name, lambda b: (load(b) or [None])[0]) for name in objects}
    bases = [b for b in dict.fromkeys(b for b, _, _ in named.values()) if b]
    if not bases:
        return [], ['No object is named like a part of a character (elena.leather.3).']
    main = max(bases, key=lambda b: sum(n[0] == b for n in named.values()))

    def near(base, material):
        return next((m for m in paks[base][0] if not m.far and m.skin and plain(m) == material), None)
    for name, obj in objects.items():
        base, material, number = named[name]
        if 'skin' not in obj or not any(k.startswith('JOINTS_') for k in obj) or not len(obj['tris']):
            if not name.startswith('Icosphere') and len(obj['tris']):      # (what Blender draws bones with)
                boneless.append(name)
            continue
        exact = paks[base][0][number] if base and number is not None else None
        place = exact or base and near(base, material) or None
        parts = sorted(set(obj['made_of'].tolist()))
        for look in parts:             # (parts joined in Blender: each keeps the material it came with)
            home, new = None, False
            if look == 'none' or place and clean(look) == plain(place):
                home = base, place
            else:
                order = ([base] if base else []) + [b for b in bases if b != base]
                home = next(((b, m) for b in order for m in [near(b, clean(look))] if m), None)
            if not home or not home[1]:
                new, home = True, (base, place) if place else (main, max((m for m in paks[main][0] if not m.far and m.skin), key=lambda m: m.vertices))
            found.append((name, obj, look, *home, new, exact is not None))
    # The versions for further away only count when the detailed one is not there; then the best of them
    best = {}
    for name, obj, look, base, m, new, exact in found:
        if not (exact and m.far):
            best[base, m.short] = None
    for name, obj, look, base, m, new, exact in found:
        if exact and m.far and best.get((base, m.short), m) is not None:
            old = best.get((base, m.short))
            if old is None or m.vertices > old.vertices:
                best[base, m.short] = m
    out, far, streams = [], [], Streams(os.path.join(folder, main + '.pak'))
    changed, fresh = {}, {}
    for name, obj, look, base, m, new, exact in found:
        if exact and m.far:
            use = best[base, m.short]
            if use is None or use.lod != m.lod:
                far.append(name)
                continue
            m = near(base, plain(m)) or m
        image, factor, uv = looks.color(look) if new else (None, None, uv_number(
            looks.names.get(look, {}).get('pbrMetallicRoughness', {}).get('baseColorTexture')))
        mesh = EditedMesh(m, obj, obj['made_of'] == look, uv, new)
        part = Part(mesh, base, {'textures': [], 'params': {}} if new else paks[base][1].get(m.material, {'textures': [], 'params': {}}),
                    paks[base][2], None)
        if new:
            if look not in fresh:
                fresh[look] = {'color': tinted(image, factor), 'normal': looks.normal(look)}
                notes.append(f'New material {clean(look)}: ' + ('its picture comes from the file' if image is not None
                                                               else 'it has no picture in the file, only its colour is used'))
            part.own, part.label, part.texture = fresh[look], clean(look), 'glb:' + look
            part.kind = next((k for k, r in MATERIAL_KINDS if re.search(r, clean(look).lower())), None) or next(
                (k for k, r in MATERIAL_KINDS if re.search(r, m.short.lower())), 'other')
        else:
            if (base, look) not in changed:
                changed[base, look] = own_pictures(looks, look, part, streams)
                if changed[base, look]:
                    notes.append(f'{clean(look)}: painted over in the file ({", ".join(changed[base, look])})')
            if changed[base, look]:
                part.own = changed[base, look]
                part.texture += '|' + look
        part.first, part.offset, part.rig, part.was = 0, np.zeros(3), rigs[obj['skin']], m.vertices
        part.name = name if len({n[2] for n in found if n[0] == name}) == 1 else f'{name} ({clean(look)})'
        out.append(part)
    if far:
        notes.append(f'{len(far)} objects are simpler versions for further away, left out: {", ".join(far[:4])}{" ..." if len(far) > 4 else ""}')
    if boneless:
        notes.append('! Without bones, left out: ' + ', '.join(boneless) + '. Copy the weights of the old part first '
                     '(README: A model without bones).')
    return out, notes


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


def joint_moves(source, target):
    """How what hangs on every joint of one rig goes to the other rig's joint of that name (see place), and that name; then the
    free joints and the head's number."""
    np, _ = _np()
    plain_names = [re.sub(r'\.\d+$', '', n) for n in source.names]
    at = {n: i for i, n in reversed(list(enumerate(target.names)))}
    src, dst = [b[:3, 3] for b in source.bind], [b[:3, 3] for b in target.bind]
    here = {n: i for i, n in reversed(list(enumerate(plain_names)))}
    limbs, warp = body_shape(np, {n: src[i] for n, i in here.items() if n in MAIN_JOINTS},
                             {n: dst[i] for n, i in at.items() if n in MAIN_JOINTS})
    moves, names = [None] * len(src), [None] * len(src)        # (a matrix, or 'torso')
    main = [i for n, i in here.items() if n in MAIN_JOINTS and n in at]
    twin = {}                          # joint of cloth -> the body's joint it follows
    shifts = {}                        # (hair_cloth_fma: how far from where the game shows it, see cloth_offset)
    for i, n in enumerate(plain_names):
        body = next((n[:k] for k in range(len(n), 0, -1) if n[k:k + 1] == '_' and n[:k] in here), None) if 'cloth' in n else None
        if body and body != 'root':
            shifts.setdefault(n[len(body) + 1:], {})[body] = src[here[body]] - src[i]
            twin[i] = here[body]
    shifts = {k: v.get('headb', np.median(np.array(list(v.values())), axis=0)) for k, v in shifts.items()}
    loose = []                         # free joints of cloth and moving hair: they go with the nearest joint of the body

    def solve(i):
        if moves[i] is not None:
            return
        parent, n = twin.get(i, source.parents[i]), plain_names[i]
        if parent >= 0:
            solve(parent)
        if n not in at and parent == here.get('pelvis') and 'cloth' in n:
            near = min(main, key=lambda k: np.linalg.norm(src[k] - src[i]))
            solve(near)
            moves[i], names[i] = moves[near], names[near]
            loose.append(i)
            return
        # (the face goes with the head and helpers with their limb, in one piece: those joints sit differently on every model)
        names[i] = n if n in at else names[parent] if parent >= 0 else 'pelvis'
        moves[i] = limbs[n] if n in limbs else 'torso' if n in TORSO or parent < 0 else moves[parent]
    for i in range(len(src)):
        solve(i)
    children = {i for i in range(len(src)) if source.parents[i] in loose}
    torso = np.array([isinstance(m, str) for m in moves])
    matrices, before = np.array([np.eye(4)[:3] if t else m for m, t in zip(moves, torso)]), np.zeros((len(src), 3))
    for i, n in enumerate(plain_names):
        shift = next((v for k, v in shifts.items() if n.endswith('_' + k)), None)
        if shift is not None and np.abs(shift).max() > 2e-3:
            before[i] = shift
            matrices[i, :, 3] += matrices[i, :, :3] @ shift
    return (matrices, torso, before, warp), names, sorted(set(loose) | children), here['headb']


def moved_part(part, moves, names, loose, head, target_names):
    """The mesh as an object for mesh_change: standing on the other character's joints, weighted to its bones."""
    np, _ = _np()
    m = part.m
    J, W = original_skin(m, int(m.skin[0].max()))
    W /= np.maximum(W.sum(1, keepdims=True), 1e-9)
    J += part.first
    if part.kind == 'hair':
        J[np.isin(J, loose)] = head
    P = m.streams[SEM_POS].astype(np.float64) + part.offset
    N = m.streams[SEM_NORMAL][:, :3].astype(np.float64)
    obj = dict(zip(('POSITION', 'NORMAL'), place(np, P, N, J, W, moves)))
    order = {n: i for i, n in reversed(list(enumerate(target_names)))}
    table = np.array([order.get(n, order['pelvis']) for n in names])
    B = table[J]
    for k in range(1, B.shape[1]):     # (bones that became the same one: their weights together)
        for q in range(k):
            same = (B[:, q] == B[:, k]) & (W[:, k] > 0)
            W[same, q] += W[same, k]
            W[same, k] = 0
    n = -(-B.shape[1] // 4) * 4
    B, W = np.pad(B, ((0, 0), (0, n - B.shape[1]))), np.pad(W, ((0, 0), (0, n - W.shape[1])))
    obj['skin'] = B.astype('<u2'), W.astype('<f4')
    obj['tris'] = m.tris.reshape(-1, 3).astype(np.int64)
    obj['uv'] = part.uv.astype(np.float64) if part.uv is not None else np.zeros((m.vertices, 2))
    obj['uv2'] = m.streams[SEM_UV2].astype(np.float64) if SEM_UV2 in m.streams and SEM_UV in m.streams else obj['uv']
    obj['extra'] = {s: a for s, a in m.streams.items() if s not in (SEM_POS, SEM_NORMAL, SEM_TANGENT, SEM_UV, SEM_UV2)}
    return obj


def by_texture(parts):
    out = {}
    for p in parts:
        out.setdefault(p.texture, []).append(p)
    return out


def same_picture(a, b):
    if a[0].own:
        return False
    ta, tb = (next((g[0].slots[k] for k in ('color', 'alpha') if k in g[0].slots), None) for g in (a, b))
    if ta is None or tb is None:
        return False
    return ta.key == tb.key or a[0].kind == b[0].kind != 'other' and safe_name(ta.art_path) == safe_name(tb.art_path) and \
        (ta.width, ta.height, ta.data_crc) == (tb.width, tb.height, tb.data_crc)


def pair_groups(source, target, fixed, pixels):
    """{texture of the source: texture of the target} for whole groups of meshes that share one; None: nothing suits.
    fixed: {target texture: source textures} already decided in this mod (another outfit with the same texture).
    pixels(texture): how many it has."""
    import math
    out, load = {}, {}
    for s in source:
        done = next((t for t, had in fixed.items() if s in had and t in target), None)
        if not done:                   # (the same picture, or another copy of it: teeth, eyes and lashes are shared by many)
            done = next((t for t in target if t not in fixed and same_picture(source[s], target[t]) and
                         target[t][0].kind != 'other'), None)
        if done:
            out[s] = done
    area = lambda g: sum(p.area for p in g)
    taken = set(out.values()) | set(fixed)

    def main(group, attribute):        # what most of the surface is
        return max({getattr(p, attribute) for p in group}, key=lambda k: sum(p.area for p in group if getattr(p, attribute) == k))
    for s in sorted((s for s in source if s not in out), key=lambda s: -area(source[s])):
        kind, clear = main(source[s], 'kind'), any('alpha' in p.slots for p in source[s])
        best, value = None, 0
        for t, group in target.items():
            if t in taken or 'color' not in group[0].slots and 'alpha' not in group[0].slots:
                continue
            their, holes = main(group, 'kind'), any('alpha' in p.slots for p in group)
            if kind == 'lash' and not holes:
                continue
            special = {'hair', 'lash', 'eyes', 'mouth'}
            full = group[0].slots.get('color') or group[0].slots['alpha']
            v = 100 + (30 if their == kind else 0 if (kind, their) == ('hair', 'lash') else -25 if their in special else 0) + (12 if holes == clear else -30) + \
                1.5 * math.log2(pixels(full)) - 4 * load.get(t, 0) + (20 if same_picture(source[s], group) else 0)
            if best is None or v > value:
                best, value = t, v
        out[s] = best
        if best:
            load[best] = load.get(best, 0) + 1
    return out


def tiles(weights):
    """[(x, y, w, h)] of a unit square for the weights, the sides in sixteenths."""
    order = sorted(range(len(weights)), key=lambda i: -weights[i])
    out = [None] * len(weights)

    def split(items, x, y, w, h):
        if len(items) == 1:
            out[items[0]] = (x, y, w, h)
            return
        cut = 1
        total = sum(weights[i] for i in items)
        while cut < len(items) - 1 and sum(weights[i] for i in items[:cut]) < total / 2:
            cut += 1
        side = max(w, h)
        part = round(16 * side * min(0.75, max(0.25, sum(weights[i] for i in items[:cut]) / total))) / 16
        part = min(max(part, 1 / 16), side - 1 / 16)
        if w >= h:
            split(items[:cut], x, y, part, h)
            split(items[cut:], x + part, y, w - part, h)
        else:
            split(items[:cut], x, y, w, part)
            split(items[cut:], x, y + part, w, h - part)
    split(order, 0.0, 0.0, 1.0, 1.0)
    return out


EDGE = 1 / 128     # of a tile's side: border around each picture of an atlas, so that neighbours do not bleed in


def uv_span(group):
    """Where the UVs of meshes start and how far they go: the part of the picture that is used, or up to 4 repeats of it."""
    np, _ = _np()
    uv = np.concatenate([p.uv[np.unique(p.m.tris)] for p in group if p.uv is not None] or [np.zeros((1, 2))]).astype(np.float64)
    low = np.floor(uv.min(0) * 64) / 64
    span = np.maximum(np.ceil(uv.max(0) * 64) / 64 - low, 1 / 64)
    whole = np.floor(uv.min(0) + 1e-3)
    wide = span > 1
    return np.where(wide, whole, low), np.where(wide, np.clip(np.ceil(uv.max(0) - whole - 1e-3), 1, 4), span)


def picture_name(group):
    """The name of the colour texture that a group of meshes shares."""
    return group[0].label or next((safe_name(p.slots['color'].art_path) for p in group if 'color' in p.slots), '')


def part_pictures(parts):
    """{colour texture: (names of the parts that show it, whether its picture comes from a .glb)}, the biggest first."""
    out, size = {}, {}
    for p in parts:
        name = picture_name([p])
        if name:
            label = p.m.short.replace(':default', '')
            shown, own = out.get(name, ([], False))
            out[name] = shown + [label] * (label not in shown), own or 'color' in p.own
            size[name] = size.get(name, 0) + p.area
    return {n: out[n] for n in sorted(out, key=lambda n: -size[n])}


def changed_textures(model, folder):
    """{<game texture>_<hash>: image} for what was painted over in a .glb."""
    out = {}
    for p in read_glb_parts(model, folder)[0]:
        if not p.label:
            out.update({safe_name(p.slots[k].art_path) + '_' + p.slots[k].key.rsplit('/', 1)[-1]: im for k, im in p.own.items() if k in p.slots})
    return out


def swap_images(target, sources, place, streams, gains, own):
    """{Texture of the target: Pillow image} for one group of target meshes. sources: [(group, Streams)] with their tiles.
    own: {(colour texture of a group, 'color' or 'normal'): image file to use instead, (.., 'plain'): True for no relief and shine}"""
    np, Image = _np()
    out = {}
    slots = {}
    for p in target:
        for kind, t in p.slots.items():
            slots.setdefault(t.key, (kind, t))
    for key, (kind, t) in slots.items():
        full = streams.find(t)[0] or t
        W, H = full.width, full.height
        sheet = Image.new('RGB', (W, H), NEUTRAL[kind])
        for (group, theirs), (x, y, w, h), gain in zip(sources, place, gains):
            mine = next((p.slots[kind] for p in group if kind in p.slots), None)
            x0, y0, tw, th = round(x * W), round(y * H), max(round(w * W), 1), max(round(h * H), 1)
            label = picture_name(group)
            file = own.get((label, kind))
            if file:
                im = Image.open(file).convert('RGBA')
                im = Image.alpha_composite(Image.new('RGBA', im.size, NEUTRAL[kind]), im).convert('RGB') if kind == 'color' else im.convert('RGB')
                im.thumbnail((4096, 4096), Image.LANCZOS)
            elif kind in group[0].own and group[0].own[kind] is not None and not (kind == 'normal' and (label, 'plain') in own):
                im = group[0].own[kind]
                im.thumbnail((4096, 4096), Image.LANCZOS)
            elif mine is None or (label, 'plain') in own and kind not in ('color', 'alpha'):
                continue
            else:
                im = texture_image(theirs.find(mine)[0] or mine, 4096).convert('RGB')
            if kind == 'color' and np.abs(gain - 1).max() > 0.02:
                a = np.asarray(im).astype(np.float32) / 255
                a = np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4) * gain.astype(np.float32)
                a = np.clip(a, 0, 1)
                a = np.where(a <= 0.0031308, a * 12.92, 1.055 * a ** (1 / 2.4) - 0.055)
                im = Image.fromarray((a * 255 + 0.5).astype(np.uint8))
            if (w, h) == (1, 1):
                sheet = im.resize((W, H), Image.LANCZOS)
                continue
            (lx, ly), (nx, ny) = uv_span(group)
            nx, ny = nx / (1 - 2 * EDGE), ny / (1 - 2 * EDGE)      # (with the border; what lies outside wraps around)
            lx, ly = lx - nx * EDGE, ly - ny * EDGE
            k = min(1, 2 * max(tw / (nx * im.width), th / (ny * im.height)))
            if k < 0.75:
                im = im.resize((max(round(im.width * k), 1), max(round(im.height * k), 1)), Image.LANCZOS)
            a = np.asarray(im)
            cols = np.floor(np.arange(max(round(nx * im.width), 1)) + lx * im.width + 0.5).astype(int) % im.width
            rows = np.floor(np.arange(max(round(ny * im.height), 1)) + ly * im.height + 0.5).astype(int) % im.height
            sheet.paste(Image.fromarray(a[rows][:, cols]).resize((tw, th), Image.LANCZOS), (x0, y0))
        out[key] = (t, sheet)
    return out


def cmd_swap(args):
    who = os.path.basename(args.to)
    if not args.model:
        for level in range(9):
            try:
                return swap(args, level)
            except NoRoomLeft as e:
                if not e.simpler:
                    break
                print('  ! That is too much for the file of the other character: a simpler version of the new one is used instead')
        sys.exit(f'{who}: the new character does not fit into this file, and there is no simpler version of it. Leave this one out.')
    try:
        return swap(args)
    except NoRoomLeft:
        print(f'  ! That is too much for {who}. Looking how much fits...', flush=True)
    folder = os.path.dirname(os.path.abspath(args.to))
    parts = glb_parts(args.model, folder)[0]
    parts = [parts[k] for k in dense_parts(parts)]
    share, shares = 0, []
    # The new parts are simplified first; when that is not enough, the game's parts are taken in their versions for further away
    for level, least in enumerate((0.25, 0.2, 0.15, 0.12)) if parts else ():
        share = room_for(args, level)
        shares.append(share)
        if share < least:
            continue
        for less in (0.96, 0.85, 0.7):
            try:
                swap(args, level, share * less)
                print('\n'.join(advice(parts, shares, who, True)))
                return
            except NoRoomLeft:
                pass
    sys.exit('\n'.join(advice(parts, shares, who, False)))


def room_for(args, level):
    """The share of the triangles of the dense parts that fits into the other character's file (0: not even without them)."""
    import contextlib
    import tempfile
    lo, hi = 0.0, 1.0
    with tempfile.TemporaryDirectory() as folder:
        def fits(share):
            trial = argparse.Namespace(**vars(args))
            trial.mod = os.path.join(folder, 'trial')
            os.makedirs(trial.mod, exist_ok=True)
            if os.path.isfile(os.path.join(args.mod, 'mod.json')):
                shutil.copyfile(os.path.join(args.mod, 'mod.json'), os.path.join(trial.mod, 'mod.json'))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    swap(trial, level, share, True)
                return True
            except NoRoomLeft:
                return False
        if not fits(0.01):
            return 0.0
        for _ in range(7):
            middle = (lo + hi) / 2
            lo, hi = (middle, hi) if fits(middle) else (lo, middle)
    return lo


def advice(parts, shares, who, done):
    """What to tell somebody whose new parts have too many vertices."""
    total = sum(p.m.vertices for p in parts)
    share = next((x for x in shares if x >= 0.03), 0) * 0.95
    if not share:
        return [f'{who}: this does not fit into the file of that character' + (
            f', not even with much simpler new parts (they have {total:,} vertices now).' if parts else
            ', and there is nothing new in the .glb that could be made simpler.') + ' Leave this one out, or remove more parts in Blender.']

    def round_down(n):
        return max(int(n) // 100 * 100, 100)
    ratio = share                  # (the vertices along UV seams stay, so fewer triangles are needed than the share of vertices)
    for _ in range(4):
        there = sum(simplified(p.m, ratio).vertices for p in parts)
        if there <= total * share * 1.02:
            break
        ratio = max(ratio * total * share / there * 0.97, 0.01)
    out = [('  ! To decide yourself what gets simpler' if done else f'{who}: the new parts have too many vertices, even for the simplest version the app '
            'would make by itself. To make it fit') + f', use the Decimate modifier in Blender with a ratio of about {max(ratio, 0.01):.2f}:',
           f'      vertices now {total:,}, room for about {round_down(total * share):,} ({total - round_down(total * share):,} too many)']
    if len(parts) > 1:
        out += [f'      {p.name}: {p.m.vertices:,} -> about {round_down(p.m.vertices * share):,}'
                for p in sorted(parts, key=lambda p: -p.m.vertices)[:12]]
    return out + ['      (Blender shows fewer vertices than counted here, because the export splits them along UV seams: go by the ratio.',
                  '      Import the .glb again afterwards: if it is still a little too much, the app simplifies the rest by itself)']


def swap(args, level=0, share=1.0, quick=False):
    """share: the dense new parts get this share of their triangles. quick: only whether it fits, without textures."""
    np, _ = _np()
    folder = os.path.dirname(os.path.abspath(args.to))
    if args.model:
        source, simpler, notes = glb_parts(args.model, folder, level)
        for x in notes if not level and share == 1 else ():
            print('  ' + ('' if x.startswith('!') else '- ') + x)
        rig = source[0].rig
        for k in dense_parts(source) if share < 1 else ():
            before = source[k].m.vertices
            source[k] = lighter(source[k], share, quick)
            print(f'  ! {source[k].name}: simplified from {before:,} to {source[k].m.vertices:,} vertices to make it fit')
    else:
        source, rig, simpler = character_parts([args.pak] + args.with_pak, chosen_pieces(args), level)
    wanted = argparse.Namespace(piece=args.to_piece)
    paths = [args.to] + args.to_with
    target, their_rig, _ = character_parts(paths, chosen_pieces(wanted))
    base = os.path.splitext(os.path.basename(args.to))[0]
    target = [p for p in target if all(b in p.skeleton.names for b in BODY)]
    if not source or not all(b in rig.names for b in BODY):
        sys.exit(f'{os.path.basename(args.model or args.pak)}: not a character with a human skeleton')
    if not target:
        sys.exit(f'{base}: not a character with a human skeleton')
    manifest_path = os.path.join(args.mod, 'mod.json')
    manifest = {'format': 1, 'name': os.path.basename(os.path.abspath(args.mod)), 'textures': []}
    if os.path.isfile(manifest_path):
        with open(manifest_path, encoding='utf-8') as f:
            manifest = json.load(f)
    own = {}
    for kind, given in (('color', args.picture), ('normal', args.normal)):
        for x in given:
            name, _, file = x.partition('=')
            if not os.path.isfile(file):
                sys.exit(f'{file or x}: no such image (written as <colour texture>=<image>)')
            own[name, kind] = file
    own.update({(n, 'plain'): True for n in args.plain})
    unknown = {n for n, _ in own} - {picture_name(g) for g in by_texture(source).values()}
    if unknown:
        sys.exit(f'{", ".join(sorted(unknown))}: no part of the character has this colour texture')
    used = manifest.setdefault('swaps', {})                # target texture -> [[source texture, tile], ...]
    mine, theirs = by_texture(source), by_texture(target)
    ways = {}
    for p in source:
        p.rig = getattr(p, 'rig', rig)
        if id(p.rig) not in ways:
            if not all(b in p.rig.names for b in BODY):
                sys.exit(f'{p.name}: its skeleton is not that of a person')
            ways[id(p.rig)] = joint_moves(p.rig, their_rig)
    streams = their_streams = Streams(args.to)

    def pixels(t):
        t = their_streams.find(t)[0] or t
        return max(t.width * t.height, 1)
    pairs = pair_groups(mine, theirs, {t: [s for s, _ in v] for t, v in used.items()}, pixels)
    objects, images = {}, {}
    for t, group in theirs.items():
        inside = sorted((s for s in mine if pairs[s] == t), key=lambda s: -sum(p.area for p in mine[s]))
        if not inside:
            continue
        ready = t in used
        changed = any(n == picture_name(mine[s]) for s in inside for n, _ in own)
        same = len(inside) == 1 and not ready and not changed and same_picture(mine[inside[0]], group)
        if ready:
            place = [tuple(next(p for s2, p in used[t] if s2 == s)) for s in inside]
        else:
            place = tiles([sum(p.area for p in mine[s]) ** 0.7 for s in inside])
            if not same:
                used[t] = [[s, list(p)] for s, p in zip(inside, place)]
        homes, gains = {}, []
        for s, (x, y, w, h) in zip(inside, place):
            low, span = uv_span(mine[s])
            for p in sorted(mine[s], key=lambda p: -p.area):
                words = set(re.findall(r'[a-z]+', p.m.short.lower()))

                def suits(q):
                    return (q.m.material.split(',')[-1] == p.m.material.split(',')[-1]) + 2 * (q.kind == p.kind) + \
                        2 * bool(words & set(re.findall(r'[a-z]+', q.m.short.lower())) - {'default', 'dirty', 'mp', 'main'}) + \
                        2 * min(q.area, p.area) / max(q.area, p.area, 1e-9) - 6 * (('alpha' in q.slots) != ('alpha' in p.slots))
                home = max(group, key=suits)
                homes[id(p)] = home
                o = moved_part(p, *ways[id(p.rig)], home.skeleton.names)
                if (w, h) != (1, 1):
                    inner = o['uv'] - low
                    inner = np.where((inner > span + 1e-3) & (span >= 1), np.mod(inner, span), np.maximum(inner, 0)) / span
                    o['uv'] = np.array([x, y]) + (EDGE + inner * (1 - 2 * EDGE)) * np.array([w, h])
                    o['uv2'] = o['uv']
                objects.setdefault(id(home), (home, []))[1].append((p, o))
            first = max(mine[s], key=lambda p: p.area)
            gains.append(first.gain / np.maximum(homes[id(first)].gain, 1e-3))
        if not same and not ready and not quick:
            images.update(swap_images(group, [(mine[s], streams) for s in inside], place, their_streams, gains, own))
    left = [p.name for s, t in pairs.items() if t is None for p in mine[s]]
    if left:
        print('  ! Nothing on the other character suits these, they are left out: ' + ', '.join(left))
    # one object per mesh of the other character
    joined = {}
    for home, parts in objects.values():
        widest = max(o['skin'][0].shape[1] for _, o in parts)
        J = np.concatenate([np.pad(o['skin'][0], ((0, 0), (0, widest - o['skin'][0].shape[1]))) for _, o in parts])
        W = np.concatenate([np.pad(o['skin'][1], ((0, 0), (0, widest - o['skin'][1].shape[1]))) for _, o in parts])
        first = np.cumsum([0] + [len(o['POSITION']) for _, o in parts])
        obj = {'POSITION': np.concatenate([o['POSITION'] for _, o in parts]), 'NORMAL': np.concatenate([o['NORMAL'] for _, o in parts]),
               'TEXCOORD_0': np.concatenate([o['uv'] for _, o in parts]), 'TEXCOORD_1': np.concatenate([o['uv2'] for _, o in parts]),
               'tris': np.concatenate([o['tris'] + n for (_, o), n in zip(parts, first)]), 'joint_names': list(home.skeleton.names),
               'made_of': np.concatenate([[p.m.short] * len(o['POSITION']) for p, o in parts]), 'moved_object': False, 'fresh': True,
               'extra': {s: np.concatenate([o['extra'][s] for _, o in parts]) for s in home.m.streams
                         if all(s in o['extra'] and o['extra'][s].shape[1] == home.m.streams[s].shape[1] for _, o in parts)}}
        for k in range(widest // 4):
            obj[f'JOINTS_{k}'], obj[f'WEIGHTS_{k}'] = J[:, k * 4:k * 4 + 4], W[:, k * 4:k * 4 + 4]
        joined[home.name] = obj
        print(f'  {", ".join(p.name for p, _ in parts)}  ->  {home.name}')
    os.makedirs(os.path.join(args.mod, 'textures'), exist_ok=True)
    where = {}
    for path in paths:
        pak = Pak(path)
        for p, o, _ in pak.items_of('VRAM_DESC'):
            where.setdefault(Texture(pak, p, o).key, []).append(game_root_of(path)[1])
    for key, (t, im) in images.items():
        stem = safe_name(t.art_path)
        name, n = stem, 1
        while any(e['image'] == f'textures/{name}.png' and e['key'] != key for e in manifest['textures']):
            n += 1
            name = f'{stem}-{n}'
        im.save(os.path.join(args.mod, 'textures', name + '.png'), compress_level=3)
        manifest['textures'] = [e for e in manifest['textures'] if e['key'] != key]
        manifest['textures'].append({'key': key, 'image': f'textures/{name}.png', 'pak': where[key][0], 'paks': where[key]})
        print(f'  texture {stem}: {im.width}x{im.height}')
    for e in manifest['textures']:                         # (another outfit with the same texture: its small copy too)
        e['paks'] += [r for r in where.get(e['key'], []) if r not in e['paks']]
    if any(len(o['POSITION']) > 65535 for o in joined.values()):       # (as many as one mesh can have)
        e = NoRoomLeft('')
        e.simpler = simpler
        raise e
    old = argparse.Namespace(mod=args.mod, pak=args.to, with_pak=args.to_with, piece=args.to_piece, keep=[], keep_missing=False)
    add_model_to_mod(f'swap-{safe_name(os.path.basename(args.model or args.pak))}.glb', old, manifest, joined)
    game, first = game_root_of(args.to)
    entry = next(e for e in manifest['meshes'] if e['paks'][0] == first)
    try:
        plan_mesh_writes(game, args.mod, entry, {}, {})
    except NoRoomLeft as e:
        e.simpler = simpler
        raise
    if quick:
        return
    textures_for_variants(old, folder, manifest)
    with open(manifest_path, 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2)
    print(f'Mod: {os.path.abspath(args.mod)} ({len(manifest["textures"])} textures, {len(manifest.get("meshes", []))} models)')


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
    p = sub.add_parser('swap', help='make (or add to) a mod folder that shows one character of a game instead of another')
    p.add_argument('mod', help='mod folder (created)')
    p.add_argument('--pak', default='', help='the character to use')
    p.add_argument('--model', default='', metavar='GLB', help='instead of --pak: a .glb with parts of one or more characters')
    p.add_argument('--with', dest='with_pak', action='append', default=[], metavar='PAK', help='more models that belong to it')
    p.add_argument('--piece', action='append', default=[], metavar='PAK:PIECE', help='only these pieces of them')
    p.add_argument('--to', required=True, metavar='PAK', help='the character that gets replaced')
    p.add_argument('--to-with', action='append', default=[], metavar='PAK', help='more models that belong to that one')
    p.add_argument('--to-piece', action='append', default=[], metavar='PAK:PIECE', help='only these pieces of them')
    p.add_argument('--picture', action='append', default=[], metavar='TEXTURE=IMAGE', help='your own image for the parts that show '
                   'this colour texture (wetsuit-color=my.png)')
    p.add_argument('--normal', action='append', default=[], metavar='TEXTURE=IMAGE', help='a normal map for the same parts '
                   '(TEXTURE is their colour texture)')
    p.add_argument('--plain', action='append', default=[], metavar='TEXTURE', help='no relief and shine of the game for these parts')
    p.set_defaults(func=cmd_swap)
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
