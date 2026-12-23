# Format notes (Uncharted 3, Nathan Drake Collection PS4; worked out on actor33/ps4/elena-yemen.pak)

All little-endian. "ptr" = a u64 offset relative to the start of a page, resolved through the fix-up table.

## Pak
Header (`hdrSize` bytes):

| off  | field |
|------|-------|
| 0x00 | magic: 0x00000A79 (actor paks), 0x00010A79 (texture dictionaries) |
| 0x04 | header size (pages start here) |
| 0x08 | login table page index, 0x0C its offset in that page |
| 0x10 | page count, 0x14 offset of the page table (entries: u32 file offset, u32 size, u32 0) |
| 0x1C | offset of the fix-up descriptor: u32 ?, u32 first entry offset, u32 entry count |
| 0x20 | size of the raw data block, which starts right after the last page (GPU data: texture mips) |

Fix-up entries, 8 bytes: u8 source page, u8 0, u8 target page, u8 0, u32 offset in the source page. Every listed
qword is a pointer into the target page. They fill the header up to `hdrSize`.

Page: 0x0C u32 page size, 0x12 u16 entry count, entries from 0x14, 16 bytes each:
ptr name, u32 item offset, u32 0x12345.

Item: ptr name, ptr type string, u32 size, u32 0x12345, 8 bytes, then the payload (at +0x20).
Types seen: GEOMETRY_1, FOREGROUND_SECTION_2, VRAM_DESC, RAW_DATA, TEXTURE_TABLE, EFFECT(_TABLE), ARTGROUP_DATA,
PACKAGE_ITEM_LOOKUP, LEVEL_PATS_1, TAG_FLOAT; dictionaries: TEXTURE_DICTIONARY, VRAM_DESC_TABLE, PAK_LOGIN_TABLE.

## VRAM_DESC (payload)
| off  | field |
|------|-------|
| 0x08 | u64 offset in the pak's raw data block |
| 0x10 | u32 byte size (tiled, all mips) |
| 0x14 | u32 hash (the same in the actor pak and the dictionary) |
| 0x1C | u32 DXGI format (71/72 BC1, 83 BC5, ...) |
| 0x20 | u32 flags: byte 3 faces (1, or 6 for cube maps), byte 2 0x0F on sRGB colour maps |
| 0x24 | u32 mip count, 0x28 width, 0x2C height |
| 0x38 | ptr cooked source path `d:/dev/.../texture2/<art path>/<16 hex hash>.ndb` |

Actor paks keep mips up to 64x64. Full size: `texturedict*/ps4/TextureDictionaries.csv` (dictionary, path = cooked
path without .ndb, ...) names the dictionary; its `<dict>-tstrm.pak`, `-tstrm-1.pak`, ... each index their own data
block with VRAM_DESC items of the same layout.

Tiling: mip 0 first, each mip padded to 8x8-element tiles (element = 4x4 block for BC, pixel otherwise), tiles row
by row, elements inside a tile in Morton order (x0 y0 x1 y1 x2 y2): GCN 1D thin, non-displayable. Cube maps: layout
not checked yet (64x64 BC1 cube = 40960 bytes, not 6 x 5120).

## Geometry
GEOMETRY_1 payload: 0x08 u32 submesh count, 0x10 ptr submesh array, 0x18 u32 section (LOD) count, 0x20 ptr,
0x38 u32 texture count, 0x40 ptr, then effect count + ptr.

GEOMETRY_1 +0x48 u32 material count, +0x50 ptr material records.

Submesh record, 0x88 bytes: 0x08 ptr name (`<actor>.PrototypeN.SubmeshM`, N = LOD), 0x10 flags, 0x20 u32 vertex count,
0x24 u32 index count, 0x28 u32 stream count, 0x30 ptr stream table, 0x40 ptr indices (u16 triangle list, outward =
counter-clockwise), 0x48 ptr material name (`<material>,<guid>,<shader>.fx`), 0x58 u32 joint count, 0x60 ptr skin.

Stream entry, 0x18 bytes: u16 1, u16 stride, u32 byte size, ptr format (4 bytes), ptr data. Format byte 0 = semantic
(0 position, 1 UV, 2 normal, 3 tangent with w = +-1, 12 second UV, or the only one on hair), byte 3 = type
(0x02 float4, 0x06 float3, 0x10 float2, 0x22 half2, 0x0A half4). Metres, Y up, character facing +Z, bind pose.
Bitangent = cross(N, T) * w points to -V. Normal maps are DirectX style (green down) in 49 of 55 character maps checked.

Skin, 0x28 bytes: u32 0, u32 total influences, ptr u16 count per vertex (1 to 6 seen), ptr u16 first influence per vertex,
ptr u16 joint indices, ptr f32 weights (sum 1 per vertex).

Material record, 0x48 bytes: ptr name, ptr shader, ptr define list, ptr hash, 0x20 ptr parameters, 0x28 ptr textures,
0x30 u32 parameter count, 0x38 u32 texture count (0x34 is larger and runs into the next materials).
Parameter, 0x18: ptr name, ptr floats, u32 float count. Texture, 0x28: ptr slot (`g_tNdFetchColor1Map`), ptr source path,
ptr cooked path (the texture key), -1, 0. g_colorTint1 * g_colorBrightness1 multiplies the colour map.

FOREGROUND_SECTION_2 (one per LOD; +n from the item start): +0x20 ptr name, +0x28 u32 skeleton id, +0x30 ptr joint name
hashes (u32 each, the skeleton's order), +0x38 f32 LOD switch distance.

## Skeleton: JOINT_HIERARCHY (payload)
0x04 u32 joint count, 0x18 ptr names (16 bytes each: u32 hash, pad, ptr name), 0x30 u32 skeleton id (matches the
model's). A model's skeleton can be in another pak: `<name>-base.pak`; Drake's (232 joints, id 437fe527) is in proto.pak.
Inside it a block starting 06 01 48 41 (offsets from its start B): B+0x0C u16 joints, B+0x0E u16 animated joints (the rest
are helpers driven by the game), B+0x28 default pose (scale4, quaternion, translation4 per joint; junk for helpers),
B+0x30 inverse bind matrices (3x4 rows, valid for all), B+0x4C sub-block; sub+0x14 -> 16 bytes per joint: flags,
i32 parent, first child, next sibling. Helper groups have parent -1.

Cloth (hero-cloth-suit.pak) has its own skeleton whose joints copy body joints with a suffix
(`l_elbow_suit_cloth_fma`), plus free simulated joints (`joint_N_...`).

Checked: all 1838 models and 1585 skeletons in Uncharted 3's actor33 parse.

## Growing a pak
Pages are at most 2 MB (0x200000) in all three games; the loader allocates each by the size in the page table, in 32 KB
steps, and the pages follow each other 16-byte aligned, then the raw data block. New data goes to the end of a page
with room (not the last one, which holds the load tables): page table size and the size at page +0x0C grow, the
file offsets of later pages shift. A pointer to it: the new offset at the pointer, the new target page in its fix-up
entry (byte 2). Vertex and index counts are in the submesh record (+0x20, +0x24), stream sizes in the stream entries (+4),
the influence total in the skin (+4). A triangle with three equal indices draws nothing (removal in place).

## .ucmod
"UCMOD" 0 0 version; u32 targets; per target: u16 path length, path, u64 original size, u32 ranges, each u64 offset,
u32 length, u32 CRC-32 of the original bytes, new bytes. Version 2 adds per target: u32 inserts, each u64 offset in the
original file, u32 length, bytes.
