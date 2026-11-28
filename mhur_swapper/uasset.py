"""
Minimal reader/rewriter for cooked Unreal Engine 4.27 packages (.uasset + .uexp)
as used by My Hero Ultra Rumble ("HerovsGame").

It only touches what is needed for a skin swap:
  * the name map (every FName string in the package, which includes asset paths
    such as /Game/Character/Ch018/Model/Default/Mesh/SK_Ch018_Default_00)
  * every header offset that moves when the name map changes size
  * export SerialOffsets
  * absolute offsets stored inside .uexp (inline bulk data and texture skip offsets)

Property data is never re-serialised, so nothing else can be corrupted.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

PACKAGE_TAG = 0x9E2A83C1
PKG_FILTER_EDITOR_ONLY = 0x80000000


class UAssetError(Exception):
    pass


# --------------------------------------------------------------------------- #
# FName hashes (written next to each name in the name map)
# --------------------------------------------------------------------------- #
def _make_deprecated_table():
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if (c & 0x80000000) else (c << 1)
        table.append(c & 0xFFFFFFFF)
    return table


_CRC_DEPRECATED = _make_deprecated_table()


def _strihash_deprecated(s: str) -> int:
    h = 0
    wide = any(ord(ch) > 0x7F for ch in s)
    for ch in s:
        c = ord(ch.upper()) if ch.isascii() else ord(ch)
        if wide:
            for b in (c & 0xFF, (c >> 8) & 0xFF):
                h = ((h >> 8) & 0x00FFFFFF) ^ _CRC_DEPRECATED[(h ^ b) & 0xFF]
        else:
            h = ((h >> 8) & 0x00FFFFFF) ^ _CRC_DEPRECATED[(h ^ c) & 0xFF]
    return h & 0xFFFF


def _strcrc32(s: str) -> int:
    return zlib.crc32(s.encode("utf-32-le")) & 0xFFFF


def name_hashes(s: str) -> tuple[int, int]:
    return _strihash_deprecated(s), _strcrc32(s)


# --------------------------------------------------------------------------- #
# binary helpers
# --------------------------------------------------------------------------- #
class _R:
    def __init__(self, b: bytes, o: int = 0):
        self.b, self.o = b, o

    def i32(self):
        v = struct.unpack_from("<i", self.b, self.o)[0]
        self.o += 4
        return v

    def u32(self):
        v = struct.unpack_from("<I", self.b, self.o)[0]
        self.o += 4
        return v

    def u16(self):
        v = struct.unpack_from("<H", self.b, self.o)[0]
        self.o += 2
        return v

    def i64(self):
        v = struct.unpack_from("<q", self.b, self.o)[0]
        self.o += 8
        return v

    def fstring(self) -> str:
        n = self.i32()
        if n == 0:
            return ""
        if n > 0:
            s = self.b[self.o:self.o + n - 1].decode("latin-1")
            self.o += n
            return s
        n = -n
        s = self.b[self.o:self.o + 2 * n - 2].decode("utf-16-le")
        self.o += 2 * n
        return s


def _w_fstring(s: str) -> bytes:
    if s == "":
        return struct.pack("<i", 0)
    try:
        enc = s.encode("ascii")
        return struct.pack("<i", len(enc) + 1) + enc + b"\x00"
    except UnicodeEncodeError:
        enc = s.encode("utf-16-le")
        return struct.pack("<i", -(len(enc) // 2 + 1)) + enc + b"\x00\x00"


# --------------------------------------------------------------------------- #
@dataclass
class _Field:
    pos: int        # absolute position in the header
    size: int       # 4 or 8


@dataclass
class UAsset:
    header: bytearray
    uexp: bytearray
    names: list[str]
    name_hashes_raw: list[tuple[int, int]]
    total_header_size: int
    name_offset: int
    name_end: int
    offset_fields: dict[str, _Field] = field(default_factory=dict)
    export_count: int = 0
    export_offset: int = 0
    import_count: int = 0
    import_offset: int = 0
    package_flags: int = 0
    export_classes: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ #
    @classmethod
    def parse(cls, uasset: bytes, uexp: bytes = b"") -> "UAsset":
        r = _R(uasset)
        if r.u32() != PACKAGE_TAG:
            raise UAssetError("not an Unreal package (bad tag)")
        legacy = r.i32()
        if legacy != -7:
            raise UAssetError(f"unsupported legacy file version {legacy} (expected UE4.27 = -7)")
        r.i32()                       # LegacyUE3Version
        r.i32()                       # FileVersionUE4 (0 = unversioned)
        r.i32()                       # FileVersionLicenseeUE4
        n_custom = r.i32()
        r.o += 20 * n_custom          # FGuid + int32
        fields: dict[str, _Field] = {}

        def mark(name, size=4):
            fields[name] = _Field(r.o, size)

        mark("TotalHeaderSize")
        total = r.i32()
        r.fstring()                   # FolderName
        flags = r.u32()
        name_count = r.i32()
        name_offset = r.i32()
        if not (flags & PKG_FILTER_EDITOR_ONLY):
            r.fstring()               # LocalizationId (editor packages only)
        r.i32(); mark("GatherableTextDataOffset"); r.i32()
        export_count = r.i32(); mark("ExportOffset"); export_offset = r.i32()
        import_count = r.i32(); mark("ImportOffset"); import_offset = r.i32()
        mark("DependsOffset"); r.i32()
        r.i32(); mark("SoftPackageReferencesOffset"); r.i32()
        mark("SearchableNamesOffset"); r.i32()
        mark("ThumbnailTableOffset"); r.i32()
        r.o += 16                     # Guid
        if not (flags & PKG_FILTER_EDITOR_ONLY):
            r.o += 16                 # PersistentGuid
        gens = r.i32()
        r.o += 8 * gens
        for _ in range(2):            # SavedByEngineVersion, CompatibleWithEngineVersion
            r.o += 2 + 2 + 2 + 4
            r.fstring()
        r.u32()                       # CompressionFlags
        if r.i32() != 0:
            raise UAssetError("compressed packages are not supported")
        r.u32()                       # PackageSource
        for _ in range(r.i32()):      # AdditionalPackagesToCook
            r.fstring()
        mark("AssetRegistryDataOffset"); r.i32()
        mark("BulkDataStartOffset", 8); r.i64()
        mark("WorldTileInfoDataOffset"); r.i32()
        n_chunks = r.i32()
        r.o += 4 * n_chunks           # ChunkIDs
        r.i32()                       # PreloadDependencyCount
        mark("PreloadDependencyOffset"); r.i32()

        if r.o > name_offset:
            raise UAssetError("package summary layout not recognised")

        # name map
        r.o = name_offset
        names, hashes = [], []
        for _ in range(name_count):
            names.append(r.fstring())
            hashes.append((r.u16(), r.u16()))
        name_end = r.o

        a = cls(bytearray(uasset), bytearray(uexp), names, hashes, total,
                name_offset, name_end, fields, export_count, export_offset,
                import_count, import_offset, flags)
        a._read_export_classes()
        return a

    # ------------------------------------------------------------------ #
    def _read_export_classes(self):
        imports = []
        r = _R(bytes(self.header), self.import_offset)
        for _ in range(self.import_count):
            r.o += 8                  # ClassPackage FName
            cls_idx = r.i32(); r.i32()
            r.i32()                   # OuterIndex
            obj = r.i32(); r.i32()
            imports.append((self.names[obj] if 0 <= obj < len(self.names) else "?"))
        r.o = self.export_offset
        out = []
        for _ in range(self.export_count):
            ci = struct.unpack_from("<i", self.header, r.o)[0]
            out.append(imports[-ci - 1] if ci < 0 and -ci - 1 < len(imports) else "?")
            r.o += 104
        self.export_classes = out

    @property
    def is_texture(self) -> bool:
        return any(c.startswith("Texture") for c in self.export_classes)

    # ------------------------------------------------------------------ #
    def rename(self, mapping: dict[str, str]) -> int:
        """Replace whole names (exact match) using mapping. Returns number changed."""
        changed = 0
        for i, n in enumerate(self.names):
            if n in mapping and mapping[n] != n:
                self.names[i] = mapping[n]
                changed += 1
        return changed

    def replace_in_names(self, func) -> int:
        """func(name) -> new name. Returns number changed."""
        changed = 0
        for i, n in enumerate(self.names):
            new = func(n)
            if new != n:
                self.names[i] = new
                changed += 1
        return changed

    # ------------------------------------------------------------------ #
    def build(self) -> tuple[bytes, bytes]:
        """Serialise back to (.uasset, .uexp) with all offsets fixed up."""
        name_blob = bytearray()
        for n, (h1, h2) in zip(self.names, self.name_hashes_raw):
            name_blob += _w_fstring(n)
            name_blob += struct.pack("<HH", *name_hashes(n))
        old = self.header
        delta = len(name_blob) - (self.name_end - self.name_offset)
        new = bytearray(old[:self.name_offset]) + name_blob + old[self.name_end:]

        def shift(pos, size):
            fmt = "<i" if size == 4 else "<q"
            v = struct.unpack_from(fmt, new, pos)[0]
            if v >= self.name_end or (size == 8 and v >= self.name_end):
                struct.pack_into(fmt, new, pos, v + delta)

        for f in self.offset_fields.values():
            shift(f.pos, f.size)
        # export table: SerialOffset is at +36 inside each 104-byte FObjectExport
        exp_off = struct.unpack_from("<i", new, self.offset_fields["ExportOffset"].pos)[0]
        for i in range(self.export_count):
            p = exp_off + i * 104 + 36
            v = struct.unpack_from("<q", new, p)[0]
            struct.pack_into("<q", new, p, v + delta)

        old_total = self.total_header_size
        new_total = old_total + delta
        uexp = bytearray(self.uexp)
        if delta and uexp:
            self._fix_uexp_offsets(uexp, old_total, new_total)
        return bytes(new), bytes(uexp)

    def _fix_uexp_offsets(self, uexp: bytearray, old_total: int, new_total: int):
        delta = new_total - old_total
        end = old_total + len(uexp)
        n = len(uexp)
        # 1) inline bulk data: the stored OffsetInFile points right after itself
        #    layout: uint32 Flags, int32 ElementCount, int32 SizeOnDisk, int64 Offset
        for st in range(12, n - 7):
            v = struct.unpack_from("<q", uexp, st)[0]
            if v != old_total + st + 8:
                continue
            flags, count, size = struct.unpack_from("<Iii", uexp, st - 12)
            if flags & 0x100:                     # payload in separate .ubulk
                continue
            if count <= 0 or size <= 0 or st + 8 + size > n:
                continue
            struct.pack_into("<q", uexp, st, v + delta)
        # 2) texture "skip offset": int64 that directly follows the FName of a
        #    pixel format (PF_DXT1, PF_BC7, ...) and points forward in the file
        if self.is_texture:
            pf = {i for i, nm in enumerate(self.names) if nm.startswith("PF_")}
            for st in range(8, n - 7):
                idx, num = struct.unpack_from("<ii", uexp, st - 8)
                if idx in pf and num == 0:
                    v = struct.unpack_from("<q", uexp, st)[0]
                    if old_total + st + 8 < v <= end:
                        struct.pack_into("<q", uexp, st, v + delta)


# --------------------------------------------------------------------------- #
def load(uasset_path: str) -> UAsset:
    uexp_path = uasset_path[:-7] + ".uexp"
    with open(uasset_path, "rb") as f:
        ua = f.read()
    try:
        with open(uexp_path, "rb") as f:
            ue = f.read()
    except FileNotFoundError:
        ue = b""
    return UAsset.parse(ua, ue)
