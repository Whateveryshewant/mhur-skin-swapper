"""Runs INSIDE Unreal Engine 4.27 (Python Editor Script Plugin).

    UE4Editor-Cmd.exe HerovsGame.uproject -run=pythonscript -script="ue_import.py" -unattended
    (the job file path is passed in the MHUR_JOB environment variable)

Job json:
{
  "fbx":        "C:/.../SK_Ch105_OrB1_00.fbx",
  "mesh":       "/Game/Character/Ch105/Model/Or/B1_00/Mesh/SK_Ch105_OrB1_00",
  "skeleton":   "/Game/Character/Ch000/Model/Default/Mesh/SK_Ch000_Default_00_Skeleton",
  "physics_asset": "/Game/.../SK_Ch105_OrB1_00_PhysicsAsset",
  "post_process_anim_blueprint": "/Game/.../ABP_Ch105_OrP1_00",
  "materials":  [{"slot": "MII_x", "path": "/Game/.../MII_x"}, ...]
}

Everything except the skeletal mesh is a PLACEHOLDER with the exact path the game
uses. Only the cooked mesh goes into the .pak; at runtime the game loads its own
skeleton, physics asset, AnimBP and materials (and the mod's materials that we
ship next to the mesh).
"""
import json
import os
import sys

import unreal

job_path = os.environ.get("MHUR_JOB") or (sys.argv[-1] if sys.argv[-1].endswith(".json") else "")
job = json.load(open(job_path, encoding="utf-8"))
assets = unreal.AssetToolsHelpers.get_asset_tools()
lib = unreal.EditorAssetLibrary


def log(msg):
    unreal.log("[MHUR] " + msg)
    print("[MHUR] " + msg)


def split(path):
    path = path.split(".")[0]
    d, n = path.rsplit("/", 1)
    return d, n


def import_fbx(fbx, dest_dir, dest_name, skeleton=None, physics=True):
    opt = unreal.FbxImportUI()
    opt.set_editor_property("import_mesh", True)
    opt.set_editor_property("import_as_skeletal", True)
    opt.set_editor_property("mesh_type_to_import", unreal.FBXImportType.FBXIT_SKELETAL_MESH)
    opt.set_editor_property("import_materials", False)
    opt.set_editor_property("import_textures", False)
    opt.set_editor_property("import_animations", False)
    opt.set_editor_property("create_physics_asset", physics)
    if skeleton:
        opt.set_editor_property("skeleton", skeleton)
    sk = opt.get_editor_property("skeletal_mesh_import_data")
    sk.set_editor_property("import_morph_targets", False)
    sk.set_editor_property("use_t0_as_ref_pose", False)
    sk.set_editor_property("update_skeleton_reference_pose", False)
    sk.set_editor_property("convert_scene", True)
    sk.set_editor_property("normal_import_method", unreal.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS)
    t = unreal.AssetImportTask()
    t.set_editor_property("filename", fbx)
    t.set_editor_property("destination_path", dest_dir)
    t.set_editor_property("destination_name", dest_name)
    t.set_editor_property("automated", True)
    t.set_editor_property("replace_existing", True)
    t.set_editor_property("save", True)
    t.set_editor_property("options", opt)
    assets.import_asset_tasks([t])
    return lib.load_asset(f"{dest_dir}/{dest_name}")


# 1. shared skeleton at the game's exact path -------------------------------------
sk_dir, sk_name = split(job["skeleton"])
skeleton = lib.load_asset(f"{sk_dir}/{sk_name}") if lib.does_asset_exist(f"{sk_dir}/{sk_name}") else None
if skeleton is None:
    base = sk_name[:-len("_Skeleton")] if sk_name.endswith("_Skeleton") else sk_name + "_Base"
    log(f"creating placeholder skeleton {sk_dir}/{sk_name}")
    import_fbx(job["fbx"], sk_dir, base, physics=False)
    if not lib.does_asset_exist(f"{sk_dir}/{sk_name}"):
        lib.rename_asset(f"{sk_dir}/{base}_Skeleton", f"{sk_dir}/{sk_name}")
    skeleton = lib.load_asset(f"{sk_dir}/{sk_name}")

# 2. placeholder materials ---------------------------------------------------------
mic_factory = unreal.MaterialInstanceConstantFactoryNew()
slot_mat = {}
for m in job["materials"]:
    d, n = split(m["path"])
    full = f"{d}/{n}"
    if not lib.does_asset_exist(full):
        assets.create_asset(n, d, unreal.MaterialInstanceConstant, mic_factory)
    slot_mat[m["slot"]] = lib.load_asset(full)

# 3. the mesh ------------------------------------------------------------------------
me_dir, me_name = split(job["mesh"])
mesh = import_fbx(job["fbx"], me_dir, me_name, skeleton=skeleton, physics=True)
if mesh is None:
    raise RuntimeError("FBX import failed - see the log above")
mats = mesh.get_editor_property("materials")
for sm in mats:
    slot = str(sm.get_editor_property("material_slot_name"))
    key = slot if slot in slot_mat else next((k for k in slot_mat if slot.startswith(k) or k.startswith(slot)), None)
    if key:
        sm.set_editor_property("material_interface", slot_mat[key])
        if str(sm.get_editor_property("material_slot_name")) != key:
            sm.set_editor_property("material_slot_name", key)
    else:
        log(f"warning: no material for slot {slot}")
mesh.set_editor_property("materials", mats)

# 4. physics asset: the import created <mesh>_PhysicsAsset next to the mesh, which is
#    the game's naming convention; if the game uses another path, point at a placeholder.
pa = job.get("physics_asset")
if pa:
    d, n = split(pa)
    if not lib.does_asset_exist(f"{d}/{n}"):
        auto = f"{me_dir}/{me_name}_PhysicsAsset"
        if lib.does_asset_exist(auto):
            lib.duplicate_asset(auto, f"{d}/{n}")
    p = lib.load_asset(f"{d}/{n}")
    if p:
        mesh.set_editor_property("physics_asset", p)

# 5. post-process AnimBP (hair / cloth physics) placeholder at the game's path
abp = job.get("post_process_anim_blueprint")
if abp:
    d, n = split(abp)
    if n.endswith("_C"):
        n = n[:-2]
    if not lib.does_asset_exist(f"{d}/{n}"):
        f = unreal.AnimBlueprintFactory()
        f.set_editor_property("target_skeleton", skeleton)
        f.set_editor_property("parent_class", unreal.AnimInstance)
        assets.create_asset(n, d, unreal.AnimBlueprint, f)
    bp = lib.load_asset(f"{d}/{n}")
    if bp:
        mesh.set_editor_property("post_process_anim_blueprint", bp.generated_class())

lib.save_loaded_asset(mesh)
lib.save_directory("/Game/", only_if_is_dirty=False, recursive=True)
log("IMPORT_OK " + job["mesh"])
