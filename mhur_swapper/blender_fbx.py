"""Headless Blender helper (Blender 4.x).

    blender -b --factory-startup -P blender_fbx.py -- fbx    in.glb out.fbx
    blender -b --factory-startup -P blender_fbx.py -- render in.glb out.png [in2.glb ...]

``fbx``    converts the merged outfit .glb into an FBX that UE4.27 can import onto the
           shared MHUR skeleton (no leaf bones, UE scale, bone rest pose preserved).
``render`` makes a front/side preview PNG (one column per input file).
"""
import math
import sys
import zlib

import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
mode = argv[0]


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def import_glb(path):
    before = set(bpy.data.objects)
    # BLENDER keeps every bone's original (UE) local rotation - required so the
    # game animations still fit; the FBX exporter writes them back unchanged.
    bpy.ops.import_scene.gltf(filepath=path, bone_heuristic="BLENDER", guess_original_bind_pose=False)
    return [o for o in bpy.data.objects if o not in before]


def to_fbx(src, dst):
    reset()
    objs = import_glb(src)
    arm = next(o for o in objs if o.type == "ARMATURE")
    # only skinned meshes (the glTF importer also adds an "Icosphere" bone-display shape)
    meshes = [o for o in objs if o.type == "MESH" and any(md.type == "ARMATURE" for md in o.modifiers)]
    junk = [o for o in objs if o.type == "MESH" and o not in meshes]
    objs = [o for o in objs if o not in junk]
    for o in junk:
        bpy.data.objects.remove(o, do_unlink=True)
    # remove helper empties created by the glTF importer (e.g. "<mesh>.ao")
    arm.parent = None
    for o in objs:
        if o.type == "EMPTY":
            bpy.data.objects.remove(o, do_unlink=True)
    name = (argv[3] if len(argv) > 3 else
            dst.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0])
    arm.name = "Armature"   # UE's FBX importer skips a root node called "Armature"
    for i, m in enumerate(meshes):
        m.name = name if i == 0 else f"{name}_{i}"
        m.data.name = m.name
    bpy.ops.object.select_all(action="DESELECT")
    for o in [arm] + meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.export_scene.fbx(
        filepath=dst, use_selection=True, object_types={"ARMATURE", "MESH"},
        add_leaf_bones=False, primary_bone_axis="Y", secondary_bone_axis="X",
        armature_nodetype="NULL", use_armature_deform_only=False,
        bake_anim=False, mesh_smooth_type="FACE", use_tspace=False,
        # metres + UnitScaleFactor=100 -> UE converts to cm, no scale on nodes
        apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL", global_scale=1.0,
        axis_forward="-Z", axis_up="Y", path_mode="STRIP")
    print("FBX_OK", dst)


def render(out, srcs):
    reset()
    sc = bpy.context.scene
    x = 0.0
    allpts = []
    for s in srcs:
        objs = import_glb(s)
        for o in [o for o in objs if o.type == "MESH" and not any(m.type == "ARMATURE" for m in o.modifiers)]:
            objs.remove(o)
            bpy.data.objects.remove(o, do_unlink=True)   # bone display shapes
        roots = [o for o in objs if o.parent is None]
        for r in roots:
            r.location.x += x
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in objs if o.type == "MESH" for c in o.bound_box]
        allpts += pts
        w = max(p.x for p in pts) - min(p.x for p in pts)
        x += max(w, 0.6) * 1.3
    lo = Vector((min(p.x for p in allpts), min(p.y for p in allpts), min(p.z for p in allpts)))
    hi = Vector((max(p.x for p in allpts), max(p.y for p in allpts), max(p.z for p in allpts)))
    c = (lo + hi) / 2
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    sc.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = max(hi.x - lo.x, hi.z - lo.z) * 1.1
    # glTF -Z forward becomes +Y in Blender; characters face -Y
    cam.location = (c.x, lo.y - 5, c.z)
    cam.rotation_euler = (math.radians(90), 0, 0)
    sc.camera = cam
    # Cycles on CPU works on machines without a GPU / OpenGL (Workbench & EEVEE need GL)
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 16
    sc.cycles.use_denoising = False
    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[1].default_value = 1.0
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.8, 0.8, 0.85, 1)
    sc.world = world
    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = 3
    sun.rotation_euler = (math.radians(50), 0, math.radians(-30))
    sc.collection.objects.link(sun)
    # flat colour per material so transferred cloth is easy to see
    palette = [(0.9, 0.75, 0.65), (0.2, 0.4, 0.9), (0.9, 0.2, 0.3), (0.2, 0.8, 0.4), (0.9, 0.7, 0.1),
               (0.6, 0.3, 0.8), (0.1, 0.8, 0.8), (0.4, 0.4, 0.4), (0.95, 0.5, 0.1), (0.5, 0.25, 0.1)]
    for i, m in enumerate(bpy.data.materials):
        m.use_nodes = True
        bsdf = m.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            for l in list(bsdf.inputs["Base Color"].links):
                m.node_tree.links.remove(l)
            col = palette[0] if any(k in m.name.lower() for k in ("skin", "face")) else palette[1 + zlib.crc32(m.name.encode()) % 9]
            bsdf.inputs["Base Color"].default_value = (*col, 1)
            bsdf.inputs["Alpha"].default_value = 1
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = 0
        m.blend_method = "OPAQUE"
    sc.render.resolution_x = int(600 * max(1, (hi.x - lo.x) / max(hi.z - lo.z, 1e-3)) )
    sc.render.resolution_y = 600
    sc.render.film_transparent = False
    sc.render.filepath = out
    bpy.ops.render.render(write_still=True)
    print("RENDER_OK", out)


if mode == "fbx":
    to_fbx(argv[1], argv[2])
elif mode == "render":
    render(argv[1], argv[2:])
else:
    raise SystemExit(f"unknown mode {mode}")
