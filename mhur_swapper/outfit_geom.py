"""Outfit transfer geometry (pure Python + numpy/scipy, no Blender needed).

Pipeline
--------
1.  Read three skinned glTF binaries (.glb) exported with CUE4Parse/MhurExport
    (or downloaded from the ultrarumble.com model viewer):
      * ``mod``     - the modded mesh (e.g. Nagant wearing the custom cloth)
      * ``source``  - the ORIGINAL game mesh that the mod replaced
      * ``target``  - the ORIGINAL game mesh of the skin you want the cloth on
2.  Classify every material slot of the mod mesh (head / outfit / unchanged)
    by comparing against the source mesh (new material names + surface distance).
3.  Re-target the chosen outfit slots from the source bind pose to the target
    bind pose.  All MHUR characters share one skeleton
    (``/Game/Character/Ch000/Model/Default/Mesh/SK_Ch000_Default_00_Skeleton``)
    so bone names line up:  v' = sum_i w_i * Bind_target_i * Bind_source_i^-1 * v
4.  Push cloth vertices that ended up inside the target body back out.
5.  Write a merged .glb = target mesh (minus hidden slots) + transferred cloth,
    using the target skeleton.  ``blender_fbx.py`` converts that to FBX for UE.
"""
from __future__ import annotations

import copy
import json
import re
import struct
from dataclasses import dataclass, field

import numpy as np

CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
HEAD_RE = re.compile(r"face|eye|brow|lash|mouth|teeth|tooth|tongue|hair|head", re.I)
OUTFIT_RE = re.compile(r"body|cloth|cos|wear|suit|jacket|coat|pants|shirt|skirt|dress|parts|cape|armor", re.I)
KEEP_RE = re.compile(r"underwear|skin", re.I)


# --------------------------------------------------------------------------- glb io
class Glb:
    def __init__(self, path: str):
        b = open(path, "rb").read()
        if b[:4] != b"glTF":
            raise ValueError(f"{path}: not a .glb file")
        n = struct.unpack_from("<I", b, 12)[0]
        self.json = json.loads(b[20:20 + n])
        o = 20 + n
        self.bin = bytearray()
        if o < len(b):
            ln = struct.unpack_from("<I", b, o)[0]
            self.bin = bytearray(b[o + 8:o + 8 + ln])
        self.path = path

    # -- reading
    def acc(self, idx: int) -> np.ndarray:
        a = self.json["accessors"][idx]
        dt = np.dtype(CT[a["componentType"]])
        nc = NC[a["type"]]
        cnt = a["count"]
        if "bufferView" not in a:
            return np.zeros((cnt, nc), dt)
        bv = self.json["bufferViews"][a["bufferView"]]
        off = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = bv.get("byteStride", 0) or dt.itemsize * nc
        raw = np.frombuffer(self.bin, np.uint8, count=stride * (cnt - 1) + dt.itemsize * nc, offset=off)
        if stride == dt.itemsize * nc:
            arr = raw.view(dt).reshape(cnt, nc)
        else:
            arr = np.lib.stride_tricks.as_strided(raw, (cnt, dt.itemsize * nc), (stride, 1)).copy().view(dt).reshape(cnt, nc)
        arr = arr.copy()
        if a.get("normalized") and dt != np.float32:
            arr = arr.astype(np.float32) / np.iinfo(dt).max
        return arr

    # -- writing
    def add_acc(self, arr: np.ndarray, target: int | None = None, normalized=False) -> int:
        arr = np.ascontiguousarray(arr)
        if arr.ndim == 1:
            arr = arr[:, None]
        ctype = {v: k for k, v in CT.items()}[arr.dtype.type]
        typ = {1: "SCALAR", 2: "VEC2", 3: "VEC3", 4: "VEC4", 16: "MAT4"}[arr.shape[1]]
        while len(self.bin) % 4:
            self.bin.append(0)
        bv = {"buffer": 0, "byteOffset": len(self.bin), "byteLength": arr.nbytes}
        if target:
            bv["target"] = target
        self.bin += arr.tobytes()
        self.json["bufferViews"].append(bv)
        a = {"bufferView": len(self.json["bufferViews"]) - 1, "componentType": ctype,
             "count": int(arr.shape[0]), "type": typ}
        if normalized:
            a["normalized"] = True
        if typ == "VEC3" and arr.dtype == np.float32:
            a["min"] = arr.min(0).tolist()
            a["max"] = arr.max(0).tolist()
        self.json["accessors"].append(a)
        return len(self.json["accessors"]) - 1

    def save(self, path: str):
        while len(self.bin) % 4:
            self.bin.append(0)
        self.json["buffers"] = [{"byteLength": len(self.bin)}]
        js = json.dumps(self.json, separators=(",", ":")).encode()
        js += b" " * ((4 - len(js) % 4) % 4)
        total = 12 + 8 + len(js) + 8 + len(self.bin)
        with open(path, "wb") as f:
            f.write(struct.pack("<4sII", b"glTF", 2, total))
            f.write(struct.pack("<I4s", len(js), b"JSON") + js)
            f.write(struct.pack("<I4s", len(self.bin), b"BIN\x00") + bytes(self.bin))


@dataclass
class Prim:
    material: str
    pos: np.ndarray            # (n,3)
    nrm: np.ndarray | None
    uvs: list                  # list[(n,2)]
    color: np.ndarray | None
    joints: np.ndarray         # (n,k) indices into skin joints
    weights: np.ndarray        # (n,k)
    idx: np.ndarray            # (m,3) triangles
    raw: dict = field(default_factory=dict)


class SkinnedMesh:
    """One skinned mesh (all primitives) + its skeleton bind pose."""

    def __init__(self, path: str):
        self.glb = g = Glb(path)
        j = g.json
        node_i = next(i for i, n in enumerate(j["nodes"]) if "mesh" in n and "skin" in n)
        self.mesh_node = node_i
        skin = j["skins"][j["nodes"][node_i]["skin"]]
        self.joint_nodes = skin["joints"]
        self.joint_names = [j["nodes"][k].get("name", f"bone{k}") for k in self.joint_nodes]
        self.name_to_joint = {n: i for i, n in enumerate(self.joint_names)}
        ibm = g.acc(skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)  # column-major -> row
        self.ibm = ibm.astype(np.float64)
        self.bind = np.linalg.inv(self.ibm)  # bone world bind matrices (mesh space)
        parent = {}
        for i, n in enumerate(j["nodes"]):
            for c in n.get("children", []):
                parent[c] = i
        self.parent_name = {}
        for k, nm in zip(self.joint_nodes, self.joint_names):
            p = parent.get(k)
            self.parent_name[nm] = j["nodes"][p].get("name") if p is not None and p in self.joint_nodes else None
        self.prims: list[Prim] = []
        for pr in j["meshes"][j["nodes"][node_i]["mesh"]]["primitives"]:
            at = pr["attributes"]
            mat = j["materials"][pr["material"]]["name"] if "material" in pr else "None"
            pos = g.acc(at["POSITION"]).astype(np.float64)
            nrm = g.acc(at["NORMAL"]).astype(np.float64) if "NORMAL" in at else None
            uvs = []
            for t in range(8):
                if f"TEXCOORD_{t}" in at:
                    uvs.append(g.acc(at[f"TEXCOORD_{t}"]).astype(np.float32))
            col = g.acc(at["COLOR_0"]) if "COLOR_0" in at else None
            js, ws = [], []
            for s in range(3):
                if f"JOINTS_{s}" in at:
                    js.append(g.acc(at[f"JOINTS_{s}"]).astype(np.int64))
                    ws.append(g.acc(at[f"WEIGHTS_{s}"]).astype(np.float64))
            idx = g.acc(pr["indices"]).reshape(-1, 3).astype(np.int64) if "indices" in pr else np.arange(len(pos)).reshape(-1, 3)
            self.prims.append(Prim(mat, pos, nrm, uvs, col, np.hstack(js), np.hstack(ws), idx, pr))

    @property
    def materials(self):
        return [p.material for p in self.prims]

    def all_vertices(self, materials=None):
        P = [p for p in self.prims if materials is None or p.material in materials]
        if not P:
            return np.zeros((0, 3)), np.zeros((0, 3))
        pos = np.vstack([p.pos for p in P])
        nrm = np.vstack([p.nrm if p.nrm is not None else np.zeros_like(p.pos) for p in P])
        return pos, nrm

    def all_triangles(self, materials=None):
        """Triangle soup (k,3,3) of the selected slots."""
        P = [p for p in self.prims if materials is None or p.material in materials]
        if not P:
            return np.zeros((0, 3, 3))
        return np.vstack([p.pos[p.idx] for p in P])


# --------------------------------------------------------------------------- analysis
def _surface_samples(tris: np.ndarray, per_tri: int = 3) -> np.ndarray:
    """Dense point samples on triangles (vertices + barycentric samples)."""
    if len(tris) == 0:
        return np.zeros((0, 3))
    pts = [tris.reshape(-1, 3), tris.mean(1)]
    rng = np.random.default_rng(0)
    for _ in range(per_tri):
        r = rng.random((len(tris), 2))
        m = r.sum(1) > 1
        r[m] = 1 - r[m]
        pts.append(tris[:, 0] + r[:, :1] * (tris[:, 1] - tris[:, 0]) + r[:, 1:] * (tris[:, 2] - tris[:, 0]))
    return np.vstack(pts)


@dataclass
class SlotInfo:
    material: str
    verts: int
    tris: int
    new_material: bool        # material name not used by the original skin
    changed: float            # fraction of vertices > threshold away from the original surface
    median_dist_mm: float
    kind: str                 # "head" | "outfit" | "retextured" | "unchanged"
    transfer: bool            # default choice for the GUI


def classify(mod: SkinnedMesh, source: SkinnedMesh | None, thr_m: float = 0.003) -> list[SlotInfo]:
    from scipy.spatial import cKDTree
    tree = None
    if source is not None:
        tree = cKDTree(_surface_samples(source.all_triangles(), 4))
    src_mats = set(source.materials) if source else set()
    out = []
    for p in mod.prims:
        if tree is not None:
            d, _ = tree.query(p.pos, k=1)
            changed = float((d > thr_m).mean())
            med = float(np.median(d) * 1000)
        else:
            changed, med = 1.0, -1.0
        new = p.material not in src_mats
        if HEAD_RE.search(p.material):
            kind = "head"
        elif changed > 0.05 or (source is None and new):
            kind = "outfit"          # new / reshaped geometry
        elif new:
            kind = "retextured"      # same shape, new material (off by default)
        else:
            kind = "unchanged"
        out.append(SlotInfo(p.material, len(p.pos), len(p.idx), new, round(changed, 3), round(med, 2), kind, kind == "outfit"))
    return out


def default_hidden_target_slots(target: SkinnedMesh) -> list[str]:
    """Target slots that are most likely the target's own clothes (hidden by default)."""
    return [m for m in target.materials if OUTFIT_RE.search(m) and not KEEP_RE.search(m) and not HEAD_RE.search(m)]


# --------------------------------------------------------------------------- retarget
def _bone_delta(mod: SkinnedMesh, target: SkinnedMesh):
    """For each mod joint: (target joint index, 4x4 delta matrix mod-bind -> target-bind)."""
    tj = np.zeros(len(mod.joint_names), np.int64)
    D = np.zeros((len(mod.joint_names), 4, 4))
    missing = []
    for i, nm in enumerate(mod.joint_names):
        a = nm
        while a is not None and a not in target.name_to_joint:
            a = mod.parent_name.get(a)
        if a is None:  # no common ancestor - fall back to the root
            a = target.joint_names[0]
            missing.append(nm)
        elif a != nm:
            missing.append(nm)
        ti = target.name_to_joint[a]
        mi = mod.name_to_joint.get(a, i)
        tj[i] = ti
        D[i] = target.bind[ti] @ mod.ibm[mi]
    return tj, D, missing


def retarget_prim(p: Prim, mod: SkinnedMesh, target: SkinnedMesh, tj, D) -> Prim:
    w = p.weights.copy()
    w /= np.clip(w.sum(1, keepdims=True), 1e-9, None)
    M = np.einsum("nk,nkij->nij", w, D[p.joints])        # blended 4x4 per vertex
    pos = np.einsum("nij,nj->ni", M[:, :3, :3], p.pos) + M[:, :3, 3]
    nrm = None
    if p.nrm is not None:
        nrm = np.einsum("nij,nj->ni", M[:, :3, :3], p.nrm)
        nrm /= np.clip(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9, None)
    joints = tj[p.joints]
    # merge duplicate joint ids (several mod bones mapped to the same target ancestor)
    jj = np.zeros_like(joints)
    ww = np.zeros_like(w)
    for r in range(len(joints)):
        acc: dict[int, float] = {}
        for k in range(joints.shape[1]):
            if w[r, k] > 0:
                acc[int(joints[r, k])] = acc.get(int(joints[r, k]), 0.0) + w[r, k]
        items = sorted(acc.items(), key=lambda t: -t[1])[: joints.shape[1]]
        for k, (b, v) in enumerate(items):
            jj[r, k], ww[r, k] = b, v
    return Prim(p.material, pos, nrm, p.uvs, p.color, jj, ww, p.idx.copy())


def _adjacency(n: int, idx: np.ndarray):
    from scipy.sparse import coo_matrix
    e = np.vstack([idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]])
    e = np.vstack([e, e[:, ::-1]])
    A = coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(n, n)).tocsr()
    A.data[:] = 1
    deg = np.asarray(A.sum(1)).ravel()
    return A, deg


def fit_to_body(prims: list[Prim], body_pos: np.ndarray, body_nrm: np.ndarray,
                margin_m: float = 0.002, reach_m: float = 0.06, smooth_iter: int = 10) -> int:
    """Push cloth vertices that are inside the target body out along the body normal.

    Returns the number of vertices moved."""
    from scipy.spatial import cKDTree
    if len(body_pos) == 0:
        return 0
    tree = cKDTree(body_pos)
    moved = 0
    for p in prims:
        d, i = tree.query(p.pos, k=1)
        q, n = body_pos[i], body_nrm[i]
        s = np.einsum("ij,ij->i", p.pos - q, n)  # signed distance along body normal
        push = np.where((s < margin_m) & (d < reach_m), margin_m - s, 0.0)
        disp = push[:, None] * n
        # smooth the displacement field over the cloth so it does not tear
        A, deg = _adjacency(len(p.pos), p.idx)
        for _ in range(smooth_iter):
            avg = (A @ disp) / np.clip(deg, 1, None)[:, None]
            disp = np.maximum(np.einsum("ij,ij->i", disp, n), np.einsum("ij,ij->i", avg, n))[:, None] * n
        p.pos = p.pos + disp
        moved += int((np.linalg.norm(disp, axis=1) > 1e-6).sum())
    return moved


# --------------------------------------------------------------------------- merge + write
def _material_index(g: Glb, name: str, template: dict | None) -> int:
    for i, m in enumerate(g.json.get("materials", [])):
        if m.get("name") == name:
            return i
    m = {"name": name}
    if template:
        m = copy.deepcopy(template)
        m["name"] = name
        m.pop("pbrMetallicRoughness", None)
    g.json.setdefault("materials", []).append(m)
    return len(g.json["materials"]) - 1


def write_merged(target: SkinnedMesh, cloth: list[Prim], hide: list[str], out_path: str,
                 rename: dict[str, str] | None = None):
    g = target.glb
    j = g.json
    mesh = j["meshes"][j["nodes"][target.mesh_node]["mesh"]]
    keep = [p.raw for p in target.prims if p.material not in set(hide)]
    n_uv = max((len(p.uvs) for p in target.prims), default=1)
    new_prims = list(keep)
    for p in cloth:
        att = {"POSITION": g.add_acc(p.pos.astype(np.float32), 34962)}
        if p.nrm is not None:
            att["NORMAL"] = g.add_acc(p.nrm.astype(np.float32), 34962)
        for t, uv in enumerate(p.uvs[:max(n_uv, 1)]):
            att[f"TEXCOORD_{t}"] = g.add_acc(uv.astype(np.float32), 34962)
        if p.color is not None:
            c = p.color
            att["COLOR_0"] = g.add_acc(c.astype(np.float32) if c.dtype != np.float32 else c, 34962)
        k = p.joints.shape[1]
        for s in range(0, k, 4):
            jj = np.zeros((len(p.pos), 4), np.uint16)
            ww = np.zeros((len(p.pos), 4), np.float32)
            jj[:, : min(4, k - s)] = p.joints[:, s:s + 4]
            ww[:, : min(4, k - s)] = p.weights[:, s:s + 4]
            att[f"JOINTS_{s // 4}"] = g.add_acc(jj, 34962)
            att[f"WEIGHTS_{s // 4}"] = g.add_acc(ww, 34962)
        name = (rename or {}).get(p.material, p.material)
        new_prims.append({"attributes": att, "indices": g.add_acc(p.idx.astype(np.uint32).ravel(), 34963),
                          "material": _material_index(g, name, None), "mode": 4})
    mesh["primitives"] = new_prims
    g.save(out_path)


# --------------------------------------------------------------------------- high level
@dataclass
class TransferReport:
    slots: list
    hidden_target_slots: list
    transferred: list
    remapped_bones: list
    pushed_vertices: int
    out_glb: str


def transfer(mod_glb: str, source_glb: str | None, target_glb: str, out_glb: str,
             transfer_slots: list[str] | None = None, hide_target_slots: list[str] | None = None,
             margin_mm: float = 2.0, fit: bool = True, rename: dict[str, str] | None = None,
             log=print) -> TransferReport:
    mod = SkinnedMesh(mod_glb)
    src = SkinnedMesh(source_glb) if source_glb else None
    tgt = SkinnedMesh(target_glb)
    slots = classify(mod, src)
    for s in slots:
        log(f"  mod slot {s.material:45s} kind={s.kind:9s} new={s.new_material!s:5s} changed={s.changed:.2f} median={s.median_dist_mm}mm")
    chosen = transfer_slots if transfer_slots is not None else [s.material for s in slots if s.transfer]
    hide = hide_target_slots if hide_target_slots is not None else default_hidden_target_slots(tgt)
    log(f"  transferring: {chosen}")
    log(f"  hiding target slots: {hide}")
    tj, D, missing = _bone_delta(mod, tgt)
    if missing:
        log(f"  {len(missing)} mod bones not in target skeleton -> mapped to nearest parent")
    cloth = [retarget_prim(p, mod, tgt, tj, D) for p in mod.prims if p.material in chosen]
    pushed = 0
    if fit:
        keep = [m for m in tgt.materials if m not in hide]
        bp, bn = tgt.all_vertices(keep)
        pushed = fit_to_body(cloth, bp, bn, margin_m=margin_mm / 1000)
        log(f"  pushed {pushed} cloth vertices out of the target body")
    write_merged(tgt, cloth, hide, out_glb, rename)
    return TransferReport([s.__dict__ for s in slots], hide, chosen, missing, pushed, out_glb)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Transfer modded outfit slots onto another skin (glb in/out)")
    ap.add_argument("mod"); ap.add_argument("source"); ap.add_argument("target"); ap.add_argument("out")
    ap.add_argument("--transfer", nargs="*"); ap.add_argument("--hide", nargs="*")
    ap.add_argument("--margin-mm", type=float, default=2.0); ap.add_argument("--no-fit", action="store_true")
    a = ap.parse_args()
    r = transfer(a.mod, a.source, a.target, a.out, a.transfer, a.hide, a.margin_mm, not a.no_fit)
    print(json.dumps(r.__dict__, indent=1, default=str)[:3000])
