"""
Skin swap engine.

Two kinds of swap:

  SLOT SWAP  ("move the whole mod")
      Every asset of the mod is moved from   Character/<src>/Model/<srcSkin>/
      to                                     Character/<dst>/Model/<dstSkin>/
      and all references inside the assets are rewritten. If the mod contains a
      full model, that model (body included) now appears on the chosen skin.

  OUTFIT TRANSFER  ("put the clothes on the other character")
      The mod's clothing is cut out of its model and fitted onto the target
      skin's own body (see outfit.py). This module prepares the materials and
      textures for that step via `relocate_assets`.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import uasset as ua
from .pak import PakReader, write_pak

CHAR_RE = re.compile(r"Character/(Ch\d{3})/Model/(Default|[A-Z][a-z]+/[A-Z]\d+_\d\d)/")


@dataclass
class ModSlot:
    ch: str            # Ch115
    folder: str        # Default | Or/B1_00
    files: list[str] = field(default_factory=list)
    has_mesh: bool = False
    mesh_name: str = ""

    @property
    def code(self) -> str:
        return "Default_00" if self.folder == "Default" else self.folder.replace("/", "")


@dataclass
class ModInfo:
    path: str
    files: dict[str, bytes]
    slots: list[ModSlot]
    other_files: list[str]

    @property
    def main_slot(self) -> ModSlot | None:
        if not self.slots:
            return None
        return sorted(self.slots, key=lambda s: (not s.has_mesh, -len(s.files)))[0]


def open_mod(path: str) -> ModInfo:
    with PakReader(path) as r:
        files = r.extract_all()
    slots: dict[tuple, ModSlot] = {}
    other = []
    for p in files:
        m = CHAR_RE.search(p)
        if not m:
            other.append(p)
            continue
        key = (m.group(1), m.group(2))
        s = slots.setdefault(key, ModSlot(*key))
        s.files.append(p)
        base = os.path.basename(p)
        if "/Mesh/SK_" in p and base.endswith(".uasset") and "_PhysicsAsset" not in base:
            s.has_mesh = True
            s.mesh_name = base[:-7]
    return ModInfo(path, files, list(slots.values()), other)


def _game_path(file_path: str) -> str:
    """HerovsGame/Content/X/Y.uasset -> /Game/X/Y"""
    p = file_path
    i = p.find("/Content/")
    if i >= 0:
        p = p[i + len("/Content/"):]
    p = os.path.splitext(p)[0]
    return "/Game/" + p


def relocate_assets(files: dict[str, bytes], src_ch: str, src_folder: str,
                    dst_ch: str, dst_folder: str, only: set[str] | None = None,
                    log=print) -> dict[str, bytes]:
    """Move every asset under Character/<src_ch>/Model/<src_folder>/ to the
    destination skin folder and rewrite all references.

    Only references to assets that are part of the mod are rewritten; references
    to the game's own assets are left alone so they keep working.
    """
    src_code = "Default_00" if src_folder == "Default" else src_folder.replace("/", "")
    dst_code = "Default_00" if dst_folder == "Default" else dst_folder.replace("/", "")
    src_dir = f"Character/{src_ch}/Model/{src_folder}/"
    dst_dir = f"Character/{dst_ch}/Model/{dst_folder}/"
    src_mesh = f"SK_{src_ch}_{src_code}"
    dst_mesh = f"SK_{dst_ch}_{dst_code}"

    def new_file_path(p: str) -> str:
        if src_dir not in p:
            return p
        p = p.replace(src_dir, dst_dir)
        d, b = os.path.split(p)
        if b.startswith(src_mesh):
            b = dst_mesh + b[len(src_mesh):]
        return d + "/" + b

    moving = [p for p in files if src_dir in p and (only is None or p in only)]
    # package path map: old /Game path -> new /Game path, and object name map
    pkg_map: dict[str, str] = {}
    obj_map: dict[str, str] = {}
    for p in moving:
        if not p.endswith(".uasset"):
            continue
        old = _game_path(p)
        new = _game_path(new_file_path(p))
        pkg_map[old] = new
        ob, nb = old.rsplit("/", 1)[1], new.rsplit("/", 1)[1]
        if ob != nb:
            obj_map[ob] = nb

    def rename(name: str) -> str:
        if name in pkg_map:
            return pkg_map[name]
        if name in obj_map:
            return obj_map[name]
        # "Default__X" / generated class names that embed a renamed object
        for o, n in obj_map.items():
            if name.endswith(o) and name.startswith(("Default__",)):
                return name[: -len(o)] + n
        return name

    out: dict[str, bytes] = {}
    moving_set = set(moving)
    for p, data in files.items():
        np_ = new_file_path(p) if p in moving_set else p
        if p.endswith(".uasset"):
            uexp_p = p[:-7] + ".uexp"
            try:
                asset = ua.UAsset.parse(data, files.get(uexp_p, b""))
                n = asset.replace_in_names(rename)
                if n:
                    hdr, exp = asset.build()
                    out[np_] = hdr
                    if uexp_p in files:
                        out[(new_file_path(uexp_p) if uexp_p in moving_set else uexp_p)] = exp
                    continue
            except ua.UAssetError as e:
                log(f"  ! could not parse {os.path.basename(p)}: {e} (copied unchanged)")
            out[np_] = data
        elif p.endswith(".uexp") and (p[:-5] + ".uasset") in files:
            # written together with its .uasset above (unless that was unchanged)
            np2 = new_file_path(p) if p in moving_set else p
            out.setdefault(np2, data)
        else:
            out[np_] = data
    return out


def slot_swap(mod: ModInfo, slot: ModSlot, dst_ch: str, dst_folder: str, out_pak: str, log=print):
    log(f"Moving {slot.ch}/{slot.folder}  ->  {dst_ch}/{dst_folder}")
    files = relocate_assets(mod.files, slot.ch, slot.folder, dst_ch, dst_folder, log=log)
    write_pak(out_pak, files)
    log(f"Saved {out_pak}  ({len(files)} files)")
    return out_pak


def output_name(mod_path: str, dst_ch: str, dst_folder: str) -> str:
    base = os.path.splitext(os.path.basename(mod_path))[0]
    base = re.sub(r"(-WindowsNoEditor)?_P$", "", base)
    tag = dst_folder.replace("/", "")
    return f"z_{base}_to_{dst_ch}_{tag}-WindowsNoEditor_P.pak"


# --------------------------------------------------------------------------- #
# helpers used by the outfit transfer
def game_to_file(game_path: str, project: str = "HerovsGame") -> str:
    """/Game/X/Y(.Y) -> HerovsGame/Content/X/Y.uasset"""
    p = game_path.split(".")[0]
    if p.startswith("/Game/"):
        p = p[len("/Game/"):]
    elif "/Content/" in p:
        p = p.split("/Content/", 1)[1]
    return f"{project}/Content/{p}.uasset"


def normalize_game_path(p: str) -> str:
    """'HerovsGame/Content/A/B.B' or '/Game/A/B.B' -> '/Game/A/B'"""
    if not p:
        return ""
    p = p.split(".")[0]
    if "/Content/" in p and not p.startswith("/Game/"):
        p = "/Game/" + p.split("/Content/", 1)[1]
    return p


def mod_dependencies(files: dict[str, bytes], roots: list[str]) -> list[str]:
    """All mod packages (file paths of .uasset) reachable from the given /Game paths."""
    by_game = {_game_path(p): p for p in files if p.endswith(".uasset")}
    todo = [normalize_game_path(r) for r in roots]
    seen: set[str] = set()
    while todo:
        g = todo.pop()
        if g in seen or g not in by_game:
            continue
        seen.add(g)
        fp = by_game[g]
        try:
            a = ua.UAsset.parse(files[fp], files.get(fp[:-7] + ".uexp", b""))
        except ua.UAssetError:
            continue
        todo += [n for n in a.names if n.startswith("/Game/") and n in by_game]
    return sorted(by_game[g] for g in seen)


def companions(files: dict[str, bytes], uasset_path: str) -> list[str]:
    base = uasset_path[:-7]
    return [base + ext for ext in (".uasset", ".uexp", ".ubulk", ".uptnl") if base + ext in files]


def move_packages(files: dict[str, bytes], pkg_map: dict[str, str], log=print) -> dict[str, bytes]:
    """Move packages (/Game/old -> /Game/new, same object name) and rewrite every
    reference to them inside the given files. Returns the new file dict."""
    out: dict[str, bytes] = {}

    def new_fp(p: str) -> str:
        g = _game_path(p)
        if g in pkg_map:
            return game_to_file(pkg_map[g])[:-7] + os.path.splitext(p)[1]
        return p

    for p, data in files.items():
        if p.endswith(".uasset"):
            uexp_p = p[:-7] + ".uexp"
            try:
                a = ua.UAsset.parse(data, files.get(uexp_p, b""))
                if a.rename(pkg_map):
                    hdr, exp = a.build()
                    out[new_fp(p)] = hdr
                    if uexp_p in files:
                        out[new_fp(uexp_p)] = exp
                    continue
            except ua.UAssetError as e:
                log(f"  ! could not parse {os.path.basename(p)}: {e}")
            out[new_fp(p)] = data
        elif p.endswith(".uexp") and (p[:-5] + ".uasset") in files:
            out.setdefault(new_fp(p), data)
        else:
            out[new_fp(p)] = data
    return out
