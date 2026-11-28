"""
Season database: every playable character, their skins, skin pictures and the
in-game mesh / folder each skin uses.

Sources
  1. Online  - ultrarumble.com (datamined from the game every update)
  2. Game    - your own MHUR install: every SK_ChXXX_* mesh found in the game paks
               is merged in so brand new skins still show up (named by code until
               the online data catches up).

The result is saved as  data/seasons/<label>/season.json  so you keep one file per
season and can switch between them.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict

SITE = "https://ultrarumble.com"
UA = {"User-Agent": "Mozilla/5.0 (MHUR-Skin-Swapper)"}

MESH_RE = re.compile(r"^SK_(Ch\d{3})_([A-Za-z]+?)([A-Z]\d+_\d\d|_\d\d)$")


def mesh_to_slot(mesh: str) -> tuple[str, str, str] | None:
    """SK_Ch018_OrE1_00 -> ('Ch018', 'Or/E1_00', 'OrE1_00')
       SK_Ch018_Default_00 -> ('Ch018', 'Default', 'Default_00')"""
    m = re.match(r"^SK_(Ch\d{3})_(.+)$", mesh)
    if not m:
        return None
    ch, code = m.group(1), m.group(2)
    if code.startswith("Default"):
        return ch, "Default", code
    mm = re.match(r"^([A-Z][a-z]+)([A-Z]\d+_\d\d)$", code)
    if mm:
        return ch, f"{mm.group(1)}/{mm.group(2)}", code
    return ch, code, code


@dataclass
class Skin:
    code: int                 # costume id (e.g. 18004100)
    name: str
    mesh: str                 # SK_Ch018_OrE1_00
    folder: str               # Or/E1_00   (under Character/Ch018/Model/)
    img: str = ""             # thumbnail url / local path
    rarity: str = ""
    colors: list = field(default_factory=list)   # colour variant names that share the mesh


@dataclass
class Character:
    code: int
    ch: str                   # Ch018
    name: str
    face: str = ""
    skins: list[Skin] = field(default_factory=list)


def _get(url: str, binary=False, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            return data if binary else data.decode("utf-8", "replace")
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5)


def _page_data(html: str) -> dict:
    m = re.search(r'id="vw-data"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("model viewer data not found - the site layout may have changed")
    return json.loads(m.group(1))


def fetch_online(progress=None) -> list[Character]:
    """Download the current season from ultrarumble.com."""
    first = _page_data(_get(SITE + "/model-viewer/"))
    chars = first["chars"]
    out: list[Character] = []

    def one(c):
        code = c["code"]
        ch = f"Ch{code:03d}"
        page = first if code == first.get("character") else _page_data(_get(f"{SITE}/model-viewer/{code}"))
        data = json.loads(_get(f"{SITE}{page['base']}data.json"))
        meshes = {str(k): v["mesh"] for k, v in data["costumes"].items()}
        by_base: dict[int, Skin] = {}
        for cos in page["costumes"]:
            base = cos.get("base", cos["code"])
            mesh = meshes.get(str(base))
            if not mesh:
                continue
            if base not in by_base:
                slot = mesh_to_slot(mesh)
                folder = slot[1] if slot else ""
                by_base[base] = Skin(base, cos["name"] if cos["code"] == base else cos["name"].split(" (")[0],
                                     mesh, folder, SITE + cos.get("img", ""), cos.get("rar", ""))
            if cos["code"] != base:
                by_base[base].colors.append(cos["name"])
        ch_obj = Character(code, ch, c["name"], SITE + c.get("face", ""), list(by_base.values()))
        return ch_obj

    with ThreadPoolExecutor(6) as ex:
        for i, res in enumerate(ex.map(one, chars)):
            out.append(res)
            if progress:
                progress(i + 1, len(chars), res.name)
    out.sort(key=lambda c: c.code)
    return out


def merge_game_meshes(chars: list[Character], mesh_paths: list[str]) -> int:
    """Add skins that exist in the game files but not in the online data."""
    known = {s.mesh for c in chars for s in c.skins}
    by_ch = {c.ch: c for c in chars}
    added = 0
    for p in mesh_paths:
        name = os.path.splitext(os.path.basename(p))[0]
        if name in known or not name.startswith("SK_Ch") or name.endswith("_PhysicsAsset"):
            continue
        slot = mesh_to_slot(name)
        if not slot or "/Model/" not in p:
            continue
        ch, folder, code = slot
        c = by_ch.get(ch)
        if c is None:
            c = Character(int(ch[2:]), ch, ch)
            chars.append(c)
            by_ch[ch] = c
        c.skins.append(Skin(0, f"New skin {code}", name, folder))
        known.add(name)
        added += 1
    return added


def scan_game_install(paks_dir: str, aes_hex: str | None = None) -> list[str]:
    """List every character mesh in the game's .pak files."""
    from .pak import PakReader, PakError
    key = bytes.fromhex(aes_hex[2:] if aes_hex and aes_hex.startswith("0x") else aes_hex) if aes_hex else None
    found = []
    for root, _, files in os.walk(paks_dir):
        if "~mods" in root.lower():
            continue
        for fn in files:
            if not fn.endswith(".pak"):
                continue
            try:
                with PakReader(os.path.join(root, fn), key) as r:
                    for e in r.entries:
                        p = r.full_path(e)
                        if "/Character/Ch" in p and "/Mesh/SK_Ch" in p and p.endswith(".uasset"):
                            found.append(p)
            except PakError:
                continue
            except Exception:
                continue
    return found


# --------------------------------------------------------------------------- #
def save(chars: list[Character], folder: str, label: str):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "season.json"), "w", encoding="utf-8") as f:
        json.dump({"label": label, "created": time.strftime("%Y-%m-%d %H:%M"),
                   "characters": [asdict(c) for c in chars]}, f, indent=1, ensure_ascii=False)


def load(path: str) -> tuple[str, list[Character]]:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    chars = []
    for c in d["characters"]:
        skins = [Skin(**s) for s in c.pop("skins")]
        chars.append(Character(**c, skins=skins))
    return d.get("label", ""), chars


def find_skin(chars: list[Character], ch: str, folder: str):
    for c in chars:
        if c.ch == ch:
            for s in c.skins:
                if s.folder == folder:
                    return c, s
            return c, None
    return None, None
