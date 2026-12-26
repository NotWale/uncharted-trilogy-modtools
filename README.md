# ucmt: Uncharted Nathan Drake Collection modding tool

Two-way 3D model exporter/importer, texture editor, and Blender modding tool for Uncharted: The Nathan Drake Collection (PS4 / PC Port).
This is built mainly for the Linux Port (unreleased) and Windows (though untested) of the Uncharted Trilogy by [Mevlock](https://github.com/Mevlock/uncharted_pc-dev).
It works best with an edited version of the Port that accepts ucmods, but should work without it too. 
I added the binaries of the moddable version, based on Mevlock's Release in the Release section.

## The app

![Main Window View](screenshots/MainView.jpg)

Start **Uncharted Trilogy ucmod Tool** from your application menu. The very first time, run `./modtool.sh` in a terminal:
that adds the menu entry. **Edit > Add this app to the application menu**
writes it again. The first start downloads Qt, numpy and Pillow into `~/.local/share/uncharted-modtool`, unless your distribution's
packages are installed (Arch: `sudo pacman -S pyside6 python-numpy python-pillow`).

- **Characters**: everybody put together the way the game does it (body, head, hair, moving jacket or skirt). Where the game
  mixes parts at random, the arrows go through them and **Shuffle** makes another mix. Switch parts off to leave them out,
  or add any other model with **+ Add a part**.
- **Models**: every single model in the game files, **Textures**: every texture, **My mods**: what you made or installed.
  Each tab has its own search. Searching for *drake* also finds the game's own name, *hero*.
- Drag turns the model, right drag moves it, the wheel zooms, a double-click resets. *Textures* and *Mods* below it show the
  model with or without its textures, and with the mods that are switched on.
- **Save as .glb** saves what you see, in one file with one skeleton. Edit it in Blender (keep the object names), then
  **Import edited .glb**, or drop the file on the window. For parts that are not in the file, the app asks whether to remove
  them in the game too. Then it builds the `.ucmod`.
- **Use instead of…** shows the character on the stage in place of others of the same game, without Blender: pick one or more in
  the list, and the app builds the mod. Every outfit is an entry of its own. When a character is too detailed for the file of the
  other one, a simpler version of it is used. To keep a part of the old one, see *Mixing two game characters* below.
- **A new model with too many vertices** is simplified until it fits. The app then says how many vertices there is room for, and
  which ratio to give the Decimate modifier in Blender if you want to choose yourself what gets simpler (put it above the
  Armature modifier, and apply it). If even the simplified model would not fit, it stops and says the same numbers.
- **Replace image** does the same for a texture; the image may have any name and size.
- **My mods**: switch on what you want to play with. Two mods that edit the same model cannot be on together. A `.ucmod`
  from someone else: **File > Install .ucmod**, or drop it on the window.
- **Launch Game** (F5) starts the chosen game with those mods. The game files are never changed.

Some models exist in simpler versions for further away (`elena-yemen-lod1`). The app always shows and saves the detailed
one, and an edited model is then used at every distance.

New characters still go through Blender: `blender/fit_character.py`, described below. Everything the app does is also a
command of `ucmt.py`.

## Versions for sharing: AppImage and .exe

```
./build.sh              # both, into dist/
./build.sh appimage     # only Linux
./build.sh windows      # only Windows
```

Runs on Linux and makes both; no Windows PC and no other programs are needed (Python 3.9 or newer with venv, internet).
The first run downloads about 400 MB into `build/work`, which can be deleted at any time. The version number is in
`build/version.txt`: raise it for every version you give away.

- **AppImage**: make it executable and start it (`chmod +x`, or the file's properties). Needs a Linux desktop from about 2022
  or newer (glibc 2.34). It adds itself to the application menu.
- **.exe**: Windows 10 (1903) or newer. The first start unpacks the app to `%LOCALAPPDATA%\uncharted-modtool` (about two
  seconds, 170 MB); a newer version replaces it. It is not signed, so Windows shows "Windows protected your PC" the first
  time: More info > Run anyway.
- Both bring their own Python and Qt. Mods, models and the Blender script are in a folder of their own: the one used before,
  or a `mods` folder beside the file, else `Documents/Uncharted ucmod Tool`. **Edit > Folders** changes it.
- With no OpenGL on Wayland the app starts again on X11 by itself.
- What goes wrong is in `app.log`: `~/.cache/uncharted-modtool/` or `%LOCALAPPDATA%\uncharted-modtool\cache\`.
- Playing with mods needs a port that has the .ucmod loader, or the second game folder described below. The app checks
  that and asks.
  
## Mods without a patch
If your version of the port cannot load `.ucmod` files, tick **Edit > Folders > My version of the port is unpatched**.
**Launch Game** then builds a second game folder that contains the changed files and links to your originals for the rest, and
starts the port with it. The originals stay untouched. It is only updated when you switch mods on or off.

The catch is size: a mod with textures copies one or two archives of about 1.4 GB each. **Delete it** on the same page frees
the space. On Windows the folder has to be on the same NTFS drive as the game.

On the command line: `python3 ucmt.py mount --game <game folder> --out <second folder> <mod>.ucmod ...`, and to delete it
`python3 ucmt.py mount --remove --out <second folder>`.

## The command line

Step 1: inspect an actor pak and export its textures. Python 3.8+, Windows and Linux. Pillow is optional, for PNG
copies (`pip install pillow`).

```
python3 ucmt.py list <actor.pak>
python3 ucmt.py export-tex <actor.pak> [--png] [--name SUBSTRING] [-o DIR] [--resident]
```

Example (Uncharted 3):

```
python3 ucmt.py list ../CUSA02320/u3data/build/main/actor33/ps4/elena-yemen.pak
python3 ucmt.py export-tex .../actor33/ps4/elena-yemen.pak --png --name tshirt
```

- `list`: the LODs, every submesh (LOD, vertices, triangles, vertex streams, material) and every texture, with its
  full streamed size and which dictionary it comes from.
- `export-tex`: DDS files (DX10 header, all mips), plus PNG with `--png`. The full-resolution copy is taken from
  `texturedict1/ps4/<dictionary>-tstrm*.pak`; `--resident` exports the pak's own small copy (64x64 at most).
  The DDS files open in GIMP, Paint.NET, Photoshop (Intel plugin) and texconv.

## Mods (texture replacement, originals untouched)

Needs numpy and Pillow (`pip install numpy pillow`). BC1 and BC3 (colour), BC4 (masks) and BC5 (normal maps, green down as
export-tex writes them). An image of another size is resized to the game's. Save yours as a normal PNG. Where the game's
texture has transparency and yours has none, the game's own is kept.

```

# 1. a mod folder from edited PNGs (named as export-tex wrote them); run again to add more
python3 ucmt.py make-mod mods/my-mod --pak ../CUSA02320/u3data/build/main/actor33/ps4/hero-london.pak my-edits/drake-london-color.png

# 2. pack it into one .ucmod file (a few MB: only the changed bytes)
python3 ucmt.py pack --game ../CUSA02320 -o mods/my-mod.ucmod mods/my-mod

# 3. play with it (several mods: separated by ;)
cd ../uncharted-linux-0.3.6.70.1
BB_MOD_PATCHES=../uncharted-modtools/mods/my-mod.ucmod ./play.sh u3
```

The game binary lays the .ucmod's bytes over its reads of those game files (BB_MOD_PATCHES, runtime_modpatch.c in
the port): nothing on disk changes, and without the variable the game is unmodded. Each range carries the CRC of the
original bytes: on another game version or dump the file is left unpatched and user/last_run.log says so
(`Mods: ... not patched`). A working mod logs `Mods: <file>: N ranges patched`.
In the launcher: Advanced page -> Environment: `BB_MOD_PATCHES=/full/path/my-mod.ucmod`.

For game builds without BB_MOD_PATCHES see *Mods without a patch* above.

## Models with skeleton (Blender)

```
python3 ucmt.py export-mesh ../CUSA02320/u3data/build/main/actor33/ps4/hero-london.pak \
        --with ../CUSA02320/u3data/build/main/actor33/ps4/hero-cloth-suit.pak -o models/drake-london.glb
```

Blender: File > Import > glTF 2.0. Nothing to install in Blender. One object per material, one armature with the game's
bone names, weights and textures (`--tex-size 4096` for the largest). `--with` puts another model on the same
rig: characters are often split (jacket, hair, head). `--lod all` adds the low-detail versions.
The game's vertex numbers are kept as the attribute `_UCMT_VID`; to keep them when exporting from Blender, tick
Data > Mesh > Attributes. The embedded normal maps have green flipped for Blender: for texture mods edit the
export-tex files instead.
Rig differences from the game: helper bones and the jacket's cloth bones are driven by code there; here they follow
the nearest body joint or the hips.

## Edited models back into the game

```
python3 ucmt.py make-mod mods/my-model --pak ../CUSA02320/u3data/build/main/actor33/ps4/hero-london.pak models/my-edit.glb
python3 ucmt.py pack --game ../CUSA02320 -o mods/my-model.ucmod mods/my-model
cd ../uncharted-linux-0.3.6.70.1
BB_MOD_PATCHES=../uncharted-modtools/mods/my-model.ucmod ./play.sh u3
```

In Blender, start from a model made by export-mesh and keep the object names. Export as glTF Binary (.glb) with
Data > Mesh > Attributes ticked (that keeps the game's vertex numbers).

- Move: anything. Shading follows.
- Remove: delete faces, or a whole object. An object missing from the .glb is REMOVED from the model when others of its
  pak are there; `make-mod --keep-missing` leaves missing ones alone (to export only a few objects).
- Add: new parts must be joined (Ctrl+J, the game object active) into one of the game's objects. They use that object's
  material and texture, so place their UVs on it; the UV map must be called UVMap. Every new vertex needs bone weights
  (a vertex group named like a bone, `headb` for the head). Changed UVs and weights are imported too.
  Blender keeps the 4 strongest weights of new vertices (Data > Skinning > Bone Influences for more).
- Limits: 65535 vertices per object; about 1.7 MB of new data for hero-london.pak (roughly 8000 added vertices with their
  shadow; a rebuilt object counts whole). New materials and new objects are not supported yet.

The invisible shadow mesh follows moves, removals and additions. Dirty versions of an outfit with the same geometry
(`-dirt-01`, ...) get the edit too. PNGs and .glb files can go into one mod. Mods that add geometry are .ucmod version 2:
they need the game binary from 2026-12-23 or later (older ones log "not readable as a .ucmod file" and start unmodded).
Two mods that both add geometry to the same pak: pack their folders together (`pack ... mods/a mods/b`) and only where
they change different objects.

## Replacing a whole character

![Replace Drake with a panda mod](screenshots/PandaMod.jpg)

Example: a rigged character (panda.glb) instead of Drake in his suit. It needs an armature with weights and a human-like
skeleton; where it stands and its size do not matter. Bone names of the Source engine, Mixamo and Unreal are known to
blender/fit_character.py; others go into STYLES at its top (it prints the character's names).

1. In the app, save the game character you want to replace (**Save as .glb**, for example *Drake, London*).
2. Blender, new file, delete everything. Import that .glb, then the new character. Save the .blend in `models/`.
3. Click the new character's mesh. If it has loose parts without bones that you want to keep, Shift+click those too (the
   order does not matter). Scripting tab > Open > blender/fit_character.py > Run. It joins the meshes on the same
   armature, moves the character onto the game's joints and saves all its textures as one image to
   `models/new_textures/<character>/`.
4. A small window names the object to use, for example `hero-london.shirt.8`, and lists with `!` anything it could not
   keep. The same is in the text `fit_character result` in the Scripting tab.
   To use another object, write its name into TARGET at the top of the script.
5. Outliner: delete every other `hero-...` mesh, keep the `..._rig`.
6. Click that object, Tab, A, X > Vertices, Tab (an empty object).
7. Click the new character, Ctrl+click that object (last), mouse over the 3D view, Ctrl+J.
8. Export > glTF 2.0 into `models/`: format glTF Binary, Data > Mesh > Attributes ticked.
9. In the app: **Import edited .glb**. It adds the textures from step 3 by itself, also for dirty versions of the outfit.

This works for every human character of the list, not only Drake: Elena, Sully, Chloe, enemies, passers-by. In step 1 save
the one you want to replace; the script finds its skeleton and the best object by itself, and the names in steps 4 to 6 are
that character's then. Each outfit is a model of its own (*Elena* and *Elena, Airport*): one mod per outfit. Enemies are
put together from shared parts, so replacing one also changes others that wear the same part.

What the game cannot do: the object is shown solid, so see-through hair or lashes get visible edges. Other outfits that
share the replaced texture show the new one too while the mod is on.

## Mixing two game characters

Example: Uncharted 2's Elena in the diving suit, with the belt of her normal outfit. All people in a game have the same bone
names, but the joints sit in different places (the diving suit is made for a taller body), so one has to be moved onto the
other's skeleton first. `blender/fit_character.py` does that as well.

1. In the app, save both as .glb (*Elena* and *Elena, Divesuit*). In Blender, new file, delete everything, import both.
2. Click one mesh of the character that should move (the suit). Scripting tab > Open > blender/fit_character.py > Run.
   All its parts stand on the other skeleton then, each still an object of its own.
3. Delete what you do not want of either one. Keep the names of the objects (endings like `.001` do not matter).
4. Adjust the rest. A belt made for thinner clothes is hidden inside thicker ones: Tab, A, then S to make it wider.
5. Export > glTF 2.0: format glTF Binary, Data > Mesh > Attributes ticked.
6. In the app: **File > Use a .glb instead of…**, and click every outfit to replace. Textures come along by themselves.

To give a part your own picture, choose it under **Your own pictures** in that window: the app puts it into the right place of
the finished texture, for every outfit you picked. A part takes one picture (and one normal map, green down). When the shape is
new too, tick **New model**, or the old texture's bumps and shine stay on it. **Use instead of…** has the same list.

New parts and pictures come from the .glb by themselves: a mesh with a material of its own keeps that material's picture, and a
game texture you painted over in Blender (Image > Pack, or saved) is used too. **Import edited .glb** does the same for one
character. New parts need bone weights. When a new part is too dense for the game's file, the app simplifies it.

### A model without bones

It needs no skeleton of its own, only the weights of the character it stands on. `blender/copy_weights.py` copies them; the
shape of the model stays. (Not **Armature Deform > With Automatic Weights**: that takes the game's helper bones at the
thighs, knees and shoulders for normal ones, and legs tear or bend wrongly.)

1. In Blender, import the game character and put the new model over it: same size, same pose.
2. Select the new model. Scripting tab > Open > blender/copy_weights.py > Run. Turn a leg and an arm in Pose Mode to test it.
   To copy from certain parts only, Shift+click those as well (the game's hair for new hair).
3. Name its UV map `UVMap`, and press + once for `UVMap.001`.
4. Click the old part, Tab, A, X > Vertices, Tab. Click the new model, Ctrl+click the empty part last, Ctrl+J. Its own
   material and picture stay.

Not yet: new materials or objects, animations, cube maps. Uncharted 3 is tested in the game,
Uncharted 1 only as far as the finished .ucmod.
Format notes: FORMAT.md.

> **No game files are included.** You need your own decrypted dump of the collection, version 1.00 or 1.02:
> EU/UK (CUSA02343), US (CUSA02320), EU/Russian (CUSA02344) or Spanish (CUSA02826); the EU single-game releases
> (CUSA03280, CUSA03281, CUSA03282) work too. The folder holds eboot.bin, big2-ps4_Shipping.elf, big3-ps4_Shipping.elf,
> sce_sys, u1data, u2data and u3data.
> Not affiliated with Sony Interactive Entertainment or Naughty Dog.
