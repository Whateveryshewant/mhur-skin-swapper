"""Outfit transfer: put the mod's clothes on another character's skin.

  mod .pak ──MhurExport──► mod.glb ─┐
  game  ──MhurExport──► source.glb ─┼─► outfit_geom (cut cloth, refit to target bones,
  game  ──MhurExport──► target.glb ─┘    push out of body) ─► merged.glb
  merged.glb ──Blender──► merged.fbx ──UE 4.27 import + cook──► SK_<target>.uasset/.uexp
  + the mod's cloth materials/textures (moved to <target skin>/Outfit/) ──► output .pak

Without the game files the original meshes are downloaded from the ultrarumble.com
model viewer instead (material paths are then guessed from the naming scheme).
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field

from . import outfit_geom as og
from . import swap
from . import ue_cook
from .pak import write_pak

HERE = os.path.dirname(os.path.abspath(__file__))
VIEWER = "https://ultrarumble.com/assets/model-viewer"
SKELETON = "/Game/Character/Ch000/Model/Default/Mesh/SK_Ch000_Default_00_Skeleton"


@dataclass
class Tools:
    exporter: str = ""          # MhurExport.exe (or MhurExport.dll -> run with dotnet)
    blender: str = ""           # blender.exe
    ue_cmd: str = ""            # UE4Editor-Cmd.exe (4.27)
    game_paks: str = ""         # ...\MyHeroUltraRumble\HerovsGame\Content\Paks
    aes: str = ""               # game AES key (0x...)
    work: str = ""              # scratch folder

    def exporter_cmd(self) -> list[str]:
        if self.exporter.lower().endswith(".dll"):
            return ["dotnet", self.exporter]
        return [self.exporter]


@dataclass
class OutfitPlan:
    """Result of the analysis step (shown in the GUI before building)."""
    mod_glb: str
    source_glb: str
    target_glb: str
    mod_info: dict
    source_info: dict
    target_info: dict
    slots: list                       # og.SlotInfo dicts
    target_slots: list[str]
    default_hidden: list[str]
    from_game: bool
    warnings: list[str] = field(default_factory=list)


def _code(folder: str) -> str:
    return "Default_00" if folder == "Default" else folder.replace("/", "")


def mesh_game_path(ch: str, folder: str) -> str:
    return f"/Game/Character/{ch}/Model/{folder}/Mesh/SK_{ch}_{_code(folder)}"


def _run(cmd, log):
    log("  $ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    for line in (r.stdout + r.stderr).splitlines()[-8:]:
        log("    " + line)
    if r.returncode != 0:
        raise RuntimeError(f"{os.path.basename(cmd[0])} failed (exit {r.returncode})")
    return r.stdout


def export_mesh(tools: Tools, paks: str, game_path: str, out_dir: str, log, aes: str = "") -> tuple[str, dict]:
    asset = swap.game_to_file(game_path)[:-7]
    cmd = tools.exporter_cmd() + ["export-mesh", "--paks", paks, "--asset", asset, "--out", out_dir]
    if aes:
        cmd += ["--aes", aes]
    _run(cmd, log)
    name = game_path.rsplit("/", 1)[1]
    glbs = glob.glob(os.path.join(out_dir, "**", name + ".glb"), recursive=True)
    if not glbs:
        raise RuntimeError(f"export of {name} produced no .glb")
    info_p = os.path.join(out_dir, name + ".info.json")
    info = json.load(open(info_p, encoding="utf-8")) if os.path.exists(info_p) else {}
    return glbs[0], info


def guess_material_path(ch: str, mat: str) -> str:
    """MII_Ch105_OrA1_00_scarf_D -> /Game/Character/Ch105/Model/Or/A1_00/Mat/MII_..."""
    m = re.match(r"^MII?_(Ch\d{3})_(Default|[A-Z][a-z]+[A-Z]\d+(?:_\d\d)?)", mat)
    if m:
        c, code = m.group(1), m.group(2)
        if code == "Default":
            folder = "Default"
        else:
            mm = re.match(r"([A-Z][a-z]+)([A-Z]\d+)(_\d\d)?", code)
            folder = f"{mm.group(1)}/{mm.group(2)}{mm.group(3) or '_00'}"
        return f"/Game/Character/{c}/Model/{folder}/Mat/{mat}"
    if mat.startswith("MI_Chara_"):
        return f"/Game/Character/Ch000/Model/Default/Mat/Material_Instance/{mat}"
    return f"/Game/Character/{ch}/Model/Default/Mat/{mat}"


def download_viewer_mesh(ch: str, folder: str, out_dir: str, log) -> tuple[str, dict]:
    name = f"SK_{ch}_{_code(folder)}"
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, name + ".glb")
    if not os.path.exists(dst):
        url = f"{VIEWER}/{ch.lower()}/{name}.glb"
        log(f"  downloading {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (MHUR-Skin-Swapper)"})
        with urllib.request.urlopen(req, timeout=60) as r, open(dst, "wb") as f:
            f.write(r.read())
    sm = og.SkinnedMesh(dst)
    info = {"mesh": mesh_game_path(ch, folder), "skeleton": SKELETON,
            "physics_asset": mesh_game_path(ch, folder) + "_PhysicsAsset",
            "post_process_anim_blueprint": "",
            "materials": [{"slot": m, "path": guess_material_path(ch, m)} for m in dict.fromkeys(sm.materials)],
            "guessed": True}
    return dst, info


def analyse(mod: swap.ModInfo, slot: swap.ModSlot, dst_ch: str, dst_folder: str,
            tools: Tools, log=print) -> OutfitPlan:
    work = os.path.join(tools.work, "outfit")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    warnings = []
    src_path = mesh_game_path(slot.ch, slot.folder)
    dst_path = mesh_game_path(dst_ch, dst_folder)
    if not slot.has_mesh:
        raise RuntimeError("This mod has no model (it only changes textures/materials), so there is "
                           "no clothing geometry to transfer. Use 'Slot swap' instead.")
    if not tools.exporter:
        raise RuntimeError("Set the MhurExport path in Settings (it ships next to the app).")
    log("1/3 reading the mod model")
    mod_glb, mod_info = export_mesh(tools, mod.path, src_path, os.path.join(work, "mod"), log)
    from_game = bool(tools.game_paks and os.path.isdir(tools.game_paks))
    log("2/3 reading the original models " + ("from your game files" if from_game else "from ultrarumble.com"))
    if from_game:
        try:
            src_glb, src_info = export_mesh(tools, tools.game_paks, src_path, os.path.join(work, "src"), log, tools.aes)
            dst_glb, dst_info = export_mesh(tools, tools.game_paks, dst_path, os.path.join(work, "dst"), log, tools.aes)
        except RuntimeError as e:
            warnings.append(f"Could not read the game files ({e}); using the online models instead.")
            from_game = False
    if not from_game:
        src_glb, src_info = download_viewer_mesh(slot.ch, slot.folder, os.path.join(work, "src"), log)
        dst_glb, dst_info = download_viewer_mesh(dst_ch, dst_folder, os.path.join(work, "dst"), log)
        warnings.append("Original models came from ultrarumble.com; material paths are guessed. "
                        "Set your game Paks folder + AES key in Settings for exact results.")
    log("3/3 finding the clothing")
    mod_m = og.SkinnedMesh(mod_glb)
    src_m = og.SkinnedMesh(src_glb)
    dst_m = og.SkinnedMesh(dst_glb)
    slots = og.classify(mod_m, src_m)
    for s in slots:
        log(f"  {s.material}: {s.kind} ({int(s.changed * 100)}% reshaped)")
    return OutfitPlan(mod_glb, src_glb, dst_glb, mod_info, src_info, dst_info,
                      [s.__dict__ for s in slots], dst_m.materials, og.default_hidden_target_slots(dst_m),
                      from_game, warnings)


def build_geometry(plan: OutfitPlan, transfer_slots: list[str], hide_slots: list[str], tools: Tools,
                   margin_mm=2.0, log=print) -> str:
    out = os.path.join(tools.work, "outfit", "merged.glb")
    og.transfer(plan.mod_glb, plan.source_glb, plan.target_glb, out, transfer_slots, hide_slots,
                margin_mm=margin_mm, log=log)
    return out


def blender(tools: Tools, *args, log=print):
    if not tools.blender:
        raise RuntimeError("Set the Blender path in Settings (Blender 4.x).")
    return _run([tools.blender, "-b", "--factory-startup", "-P", os.path.join(HERE, "blender_fbx.py"), "--", *args], log)


def preview(tools: Tools, out_png: str, glbs: list[str], log=print) -> str:
    blender(tools, "render", out_png, *glbs, log=log)
    return out_png


def build_pak(mod: swap.ModInfo, slot: swap.ModSlot, dst_ch: str, dst_folder: str, plan: OutfitPlan,
              merged_glb: str, transfer_slots: list[str], hide_slots: list[str], out_pak: str,
              tools: Tools, log=print) -> str:
    work = os.path.join(tools.work, "outfit")
    dst_path = mesh_game_path(dst_ch, dst_folder)
    mesh_name = dst_path.rsplit("/", 1)[1]
    fbx = os.path.join(work, mesh_name + ".fbx")
    log("Converting to FBX (Blender)")
    blender(tools, "fbx", merged_glb, fbx, mesh_name, log=log)

    # mod materials for the transferred slots -> moved to <target>/Outfit/ so they never
    # overwrite anything the game (or the source character) uses
    mod_slot_path = {m["slot"]: swap.normalize_game_path(m["path"]) for m in plan.mod_info.get("materials", [])}
    roots = [mod_slot_path.get(s, "") for s in transfer_slots]
    deps = swap.mod_dependencies(mod.files, [r for r in roots if r])
    sub = {c: mod.files[c] for d in deps for c in swap.companions(mod.files, d)}
    outfit_dir = f"/Game/Character/{dst_ch}/Model/{dst_folder}/Outfit"
    pkg_map = {swap._game_path(d): f"{outfit_dir}/{swap._game_path(d).rsplit('/', 1)[1]}" for d in deps}
    moved = swap.move_packages(sub, pkg_map, log)
    log(f"  {len(deps)} mod material/texture packages moved to {outfit_dir}")

    materials = [m for m in plan.target_info.get("materials", []) if m["slot"] not in hide_slots]
    materials = [{"slot": m["slot"], "path": swap.normalize_game_path(m["path"])} for m in materials]
    for s in transfer_slots:
        p = mod_slot_path.get(s, "")
        materials.append({"slot": s, "path": pkg_map.get(p, p) or f"{outfit_dir}/{s}"})
    seen = set()
    materials = [m for m in materials if not (m["slot"] in seen or seen.add(m["slot"]))]
    if not plan.target_info.get("post_process_anim_blueprint"):
        log("  note: target's post-process AnimBP unknown (no game files) - hair/cloth physics "
            "of the target skin may be stiff in game")
    job = {"fbx": fbx, "mesh": dst_path,
           "skeleton": swap.normalize_game_path(plan.target_info.get("skeleton") or SKELETON),
           "physics_asset": swap.normalize_game_path(plan.target_info.get("physics_asset") or dst_path + "_PhysicsAsset"),
           "post_process_anim_blueprint": swap.normalize_game_path(plan.target_info.get("post_process_anim_blueprint", "")),
           "materials": materials}

    manual = os.path.join(os.path.dirname(out_pak) or ".", os.path.splitext(os.path.basename(out_pak))[0] + "_manual")
    ue = ue_cook.find_ue(tools.ue_cmd)
    if not ue:
        os.makedirs(manual, exist_ok=True)
        shutil.copy(fbx, manual)
        json.dump(job, open(os.path.join(manual, "ue_job.json"), "w"), indent=1)
        write_pak(os.path.join(manual, "materials_only_P.pak"), moved)
        raise RuntimeError("Unreal Engine 4.27 was not found, so the new model could not be cooked.\n"
                           f"Everything up to the cook step is saved in:\n{manual}\n"
                           "Install UE 4.27 (free, Epic Games Launcher) and set its path in Settings.")
    log("Cooking with Unreal Engine 4.27 (takes a few minutes the first time)")
    uproject = ue_cook.make_project(work if not tools.work else tools.work)
    ue_cook.clean_project(uproject)
    ue_cook.import_job(ue, uproject, job, work, log)
    ue_cook.cook(ue, uproject, log)
    cooked = ue_cook.collect(uproject, [dst_path])
    if not any(k.endswith(".uasset") for k in cooked):
        raise RuntimeError("Cook finished but the mesh was not found in Saved/Cooked")
    files = dict(moved)
    files.update(cooked)
    write_pak(out_pak, files)
    log(f"Saved {out_pak} ({len(files)} files)")
    return out_pak


def output_name(mod_path: str, dst_ch: str, dst_folder: str) -> str:
    return swap.output_name(mod_path, dst_ch, dst_folder).replace("_to_", "_outfit_on_")
