"""
Unreal Engine .pak reader (versions 3-11, uncompressed or zlib) and writer.

The writer produces the same simple layout that MHUR mods ship with
(pak version 3, uncompressed, unencrypted) which UE4.27 loads without issues.
"""
from __future__ import annotations

import hashlib
import io
import os
import struct
import zlib
from dataclasses import dataclass

PAK_MAGIC = 0x5A6F12E1
COMPRESS_NONE = 0
COMPRESS_ZLIB = 1


class PakError(Exception):
    pass


def _rstr(f) -> str:
    n = struct.unpack("<i", f.read(4))[0]
    if n == 0:
        return ""
    if n > 0:
        return f.read(n)[:-1].decode("latin-1")
    return f.read(-n * 2)[:-2].decode("utf-16-le")


def _wstr(s: str) -> bytes:
    try:
        b = s.encode("ascii") + b"\x00"
        return struct.pack("<i", len(b)) + b
    except UnicodeEncodeError:
        b = s.encode("utf-16-le") + b"\x00\x00"
        return struct.pack("<i", -(len(b) // 2)) + b


@dataclass
class PakEntry:
    path: str
    offset: int
    size: int
    uncompressed: int
    compression: int          # 0 none, otherwise index into method names (1-based)
    blocks: list              # [(start, end)] absolute or relative
    encrypted: bool
    block_size: int


class PakReader:
    def __init__(self, path: str, aes_key: bytes | None = None):
        self.path = path
        self.aes_key = aes_key
        self.f = open(path, "rb")
        self.entries: list[PakEntry] = []
        self.mount_point = ""
        self.version = 0
        self.compression_methods: list[str] = []
        self._read_index()

    # ------------------------------------------------------------------ #
    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _decrypt(self, data: bytes) -> bytes:
        if not self.aes_key:
            raise PakError("this pak is encrypted - an AES key is required")
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        d = Cipher(algorithms.AES(self.aes_key), modes.ECB()).decryptor()
        return d.update(data) + d.finalize()

    def _find_footer(self):
        f = self.f
        f.seek(0, 2)
        size = f.tell()
        # footer sizes for the different versions
        for footer_size in (221, 225, 189, 205, 61, 44):
            if size < footer_size:
                continue
            f.seek(size - footer_size)
            data = f.read(footer_size)
            for off in range(0, footer_size - 44 + 1):
                if struct.unpack_from("<I", data, off)[0] == PAK_MAGIC:
                    enc_flag_pos = off - 1
                    ver = struct.unpack_from("<i", data, off + 4)[0]
                    idx_off, idx_size = struct.unpack_from("<qq", data, off + 8)
                    encrypted_index = enc_flag_pos >= 0 and data[enc_flag_pos] == 1 and ver >= 4
                    methods = []
                    tail = data[off + 8 + 16 + 20:]
                    if ver >= 8 and len(tail) >= 32:
                        for k in range(len(tail) // 32):
                            nm = tail[k * 32:(k + 1) * 32].split(b"\x00")[0].decode("latin-1")
                            if nm:
                                methods.append(nm)
                    if 0 < idx_off < size and 0 < idx_size < size:
                        return ver, idx_off, idx_size, encrypted_index, methods
        raise PakError("not a valid .pak file (footer not found)")

    def _read_entry(self, r, ver) -> tuple:
        offset, size, unc = struct.unpack("<qqq", r.read(24))
        if ver >= 8:
            comp = struct.unpack("<B" if ver == 8 else "<I", r.read(1 if ver == 8 else 4))[0]
        else:
            comp = struct.unpack("<I", r.read(4))[0]
        if ver <= 1:
            r.read(8)
        r.read(20)  # sha1
        blocks, enc, bsize = [], False, 0
        if ver >= 3:
            if comp != 0:
                n = struct.unpack("<I", r.read(4))[0]
                blocks = [struct.unpack("<qq", r.read(16)) for _ in range(n)]
            enc = r.read(1)[0] == 1
            bsize = struct.unpack("<I", r.read(4))[0]
        return offset, size, unc, comp, blocks, enc, bsize

    def _read_index(self):
        ver, idx_off, idx_size, enc_index, methods = self._find_footer()
        self.version = ver
        self.compression_methods = methods or ["Zlib", "Gzip", "Oodle"]
        self.f.seek(idx_off)
        raw = self.f.read(idx_size)
        if enc_index:
            raw = self._decrypt(raw)
        r = io.BytesIO(raw)
        self.mount_point = _rstr(r)
        count = struct.unpack("<i", r.read(4))[0]
        if ver < 10:
            for _ in range(count):
                p = _rstr(r)
                e = self._read_entry(r, ver)
                self.entries.append(PakEntry(p, *e))
            return
        # v10/v11: path hash index + full directory index + encoded entries
        r.read(8)  # path hash seed
        has_phi = struct.unpack("<i", r.read(4))[0]
        if has_phi:
            r.read(8 + 8 + 20)
        has_fdi = struct.unpack("<i", r.read(4))[0]
        if not has_fdi:
            raise PakError("pak has no full directory index")
        fdi_off, fdi_size = struct.unpack("<qq", r.read(16))
        r.read(20)
        enc_size = struct.unpack("<i", r.read(4))[0]
        encoded = r.read(enc_size)
        n_files = struct.unpack("<i", r.read(4))[0]
        unencoded = [self._read_entry(r, ver) for _ in range(n_files)]

        self.f.seek(fdi_off)
        fdi = self.f.read(fdi_size)
        if enc_index:
            fdi = self._decrypt(fdi)
        d = io.BytesIO(fdi)
        for _ in range(struct.unpack("<i", d.read(4))[0]):
            dname = _rstr(d)
            for _ in range(struct.unpack("<i", d.read(4))[0]):
                fname = _rstr(d)
                loc = struct.unpack("<i", d.read(4))[0]
                if loc >= 0:
                    e = self._decode_entry(encoded, loc)
                else:
                    e = unencoded[-loc - 1]
                p = (dname + fname).lstrip("/")
                self.entries.append(PakEntry(p, *e))

    def _decode_entry(self, buf: bytes, pos: int):
        v = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        comp_block_size = (v & 0x3F) << 11
        n_blocks = (v >> 6) & 0xFFFF
        enc = bool((v >> 22) & 1)
        comp = (v >> 23) & 0x3F
        unc32 = (v >> 29) & 1
        size32 = (v >> 30) & 1
        off32 = (v >> 31) & 1
        if comp_block_size == 0x3F << 11:
            comp_block_size = struct.unpack_from("<I", buf, pos)[0]
            pos += 4

        def rd(is32):
            nonlocal pos
            if is32:
                x = struct.unpack_from("<I", buf, pos)[0]; pos += 4
            else:
                x = struct.unpack_from("<q", buf, pos)[0]; pos += 8
            return x

        offset = rd(off32)
        unc = rd(unc32)
        size = rd(size32) if comp else unc
        # header size of the inline entry record for v11
        hdr = 8 + 8 + 8 + 4 + 20 + 1 + 4 + ((4 + 16 * n_blocks) if comp else 0)
        blocks = []
        if comp:
            if n_blocks == 1 and not enc:
                blocks = [(hdr, hdr + size)]
            else:
                start = hdr
                for _ in range(n_blocks):
                    bs = struct.unpack_from("<I", buf, pos)[0]; pos += 4
                    blocks.append((start, start + bs))
                    start += (bs + 15) & ~15 if enc else bs
        return offset, size, unc, comp, blocks, enc, comp_block_size

    # ------------------------------------------------------------------ #
    def _entry_header_size(self, e: PakEntry) -> int:
        base = 8 + 8 + 8 + 4 + 20
        if self.version == 8:
            base = 8 + 8 + 8 + 1 + 20
        if self.version >= 3:
            base += 1 + 4
            if e.compression:
                base += 4 + 16 * len(e.blocks)
        return base

    def read(self, e: PakEntry) -> bytes:
        f = self.f
        data_start = e.offset + self._entry_header_size(e)
        if e.compression == 0:
            f.seek(data_start)
            size = e.size
            if e.encrypted:
                size = (size + 15) & ~15
            data = f.read(size)
            if e.encrypted:
                data = self._decrypt(data)[:e.size]
            return data
        method = self.compression_methods[e.compression - 1] if e.compression - 1 < len(self.compression_methods) else "?"
        if method.lower() not in ("zlib", "gzip"):
            raise PakError(f"compression '{method}' is not supported - re-save the mod without compression")
        out = bytearray()
        rel = self.version >= 5
        for (s, t) in e.blocks:
            a = e.offset + s if rel else s
            b = e.offset + t if rel else t
            f.seek(a)
            blk = f.read(b - a)
            if e.encrypted:
                blk = self._decrypt(blk + b"\x00" * ((16 - len(blk) % 16) % 16))[: b - a]
            out += zlib.decompress(blk)
        return bytes(out[: e.uncompressed])

    def full_path(self, e: PakEntry) -> str:
        mp = self.mount_point.replace("\\", "/")
        while mp.startswith("../"):
            mp = mp[3:]
        mp = mp.lstrip("/")
        p = e.path.replace("\\", "/")
        return (mp + p) if not p.startswith(mp) else p

    def extract_all(self) -> dict[str, bytes]:
        return {self.full_path(e): self.read(e) for e in self.entries}


# --------------------------------------------------------------------------- #
def write_pak(out_path: str, files: dict[str, bytes], mount_point: str = "../../../"):
    """Write an uncompressed, unencrypted version-3 pak.

    files: {"HerovsGame/Content/...": bytes}
    """
    # use the longest common directory as mount point (same as UnrealPak)
    paths = sorted(files)
    common = os.path.commonprefix(paths)
    common = common[: common.rfind("/") + 1] if "/" in common else ""
    mp = mount_point + common
    buf = io.BytesIO()
    index_entries = []
    for p in paths:
        data = files[p]
        sha = hashlib.sha1(data).digest()
        off = buf.tell()
        rec = struct.pack("<qqqI", 0, len(data), len(data), COMPRESS_NONE) + sha + b"\x00" + struct.pack("<I", 0)
        buf.write(rec)
        buf.write(data)
        idx_rec = struct.pack("<qqqI", off, len(data), len(data), COMPRESS_NONE) + sha + b"\x00" + struct.pack("<I", 0)
        index_entries.append((p[len(common):], idx_rec))
    index = io.BytesIO()
    index.write(_wstr(mp))
    index.write(struct.pack("<i", len(index_entries)))
    for rel, rec in index_entries:
        index.write(_wstr(rel))
        index.write(rec)
    idx = index.getvalue()
    idx_off = buf.tell()
    buf.write(idx)
    buf.write(struct.pack("<IIqq", PAK_MAGIC, 3, idx_off, len(idx)))
    buf.write(hashlib.sha1(idx).digest())
    with open(out_path, "wb") as f:
        f.write(buf.getvalue())
