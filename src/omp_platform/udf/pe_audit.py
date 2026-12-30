"""Fail-closed PE32+ and little-endian ELF64 import inspection, without loading code."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import struct

from .ast_sandbox import MATH, NUMERIC, UdfError, _FORBIDDEN, read_regular

Import = tuple[str, str, str]


@dataclass(frozen=True)
class UdfAbiProfile:
    platform: str
    allowed: frozenset[Import]

    def __post_init__(self):
        object.__setattr__(self, "allowed", frozenset(self.allowed))

    @classmethod
    def fluent_242(cls, platform: str):
        if platform not in ("windows", "linux"):
            raise ValueError("Unsupported UDF platform")
        win = platform == "windows"
        crt = ("msvcrt.dll", "ucrtbase.dll") if win else ("libm.so.6",)
        # Empty version means an unversioned import, never a wildcard.
        imports = {(lib, fn, "") for lib in crt for fn in MATH}
        if win:
            # 24.2 3ddp_node F_PROFILE resolves the compact storage slot through this data export.
            imports.add(("fl_mpi2420.exe", "svarIndexMap", ""))
        if not win:
            imports.update(("libm.so.6", fn, "GLIBC_2.2.5") for fn in MATH)
        runtime = "fluent.dll" if win else "libfluent.so"
        accessors = {"udf_" + n for n in NUMERIC} | {"udf_profile", "udf_face_count"}
        imports.update((runtime, fn, "") for fn in accessors)
        return cls(platform, frozenset(imports))


@dataclass(frozen=True)
class BinaryAudit:
    binary_sha256: str
    imports: tuple[Import, ...]
    exports: tuple[str, ...]


def _require(ok, code="UDF_BINARY_MALFORMED"):
    if not ok:
        raise UdfError(code)


def _pe(raw):
    import pefile

    pe = pefile.PE(data=raw, fast_load=False)
    opt = pe.OPTIONAL_HEADER
    _require(pe.FILE_HEADER.Machine == 0x8664 and opt.Magic == 0x20B and pe.is_dll()
             and len(opt.DATA_DIRECTORY) == 16 and len(pe.sections) == pe.FILE_HEADER.NumberOfSections > 0)
    for section in pe.sections:
        _require(section.Characteristics & 0xA0000000 != 0xA0000000, "UDF_RWX_DENIED")
        _require(section.PointerToRawData + section.SizeOfRawData <= len(raw))
    _require(not opt.DATA_DIRECTORY[9].VirtualAddress, "UDF_TLS_DENIED")
    imports = []
    exports = []
    for idx, key, size in ((1, "DIRECTORY_ENTRY_IMPORT", 20), (13, "DIRECTORY_ENTRY_DELAY_IMPORT", 32)):
        directory = opt.DATA_DIRECTORY[idx]
        if not directory.VirtualAddress:
            _require(not directory.Size)
            continue
        descriptors = getattr(pe, key, ())
        _require(descriptors and directory.Size >= (len(descriptors) + 1) * size)
        for i, desc in enumerate(descriptors):
            _require(pe.get_offset_from_rva(directory.VirtualAddress + i * size) == desc.struct.get_file_offset())
            provider = desc.dll.decode("ascii").lower()
            if idx == 13:
                _require(desc.struct.grAttrs == 1)
                table = desc.struct.pINT
            else:
                table = desc.struct.OriginalFirstThunk or desc.struct.FirstThunk
            _require(table and desc.imports)
            for j, imp in enumerate(desc.imports):
                thunk = pe.get_qword_at_rva(table + j * 8)
                _require(imp.name and not imp.import_by_ordinal and not thunk >> 63, "UDF_ORDINAL_DENIED")
                _require(pe.get_string_at_rva(thunk + 2) == imp.name)
                imports.append((provider, imp.name.decode("ascii"), ""))
            _require(pe.get_qword_at_rva(table + len(desc.imports) * 8) == 0)
        _require(pe.get_data(directory.VirtualAddress + len(descriptors) * size, size) == bytes(size))
    directory = opt.DATA_DIRECTORY[0]
    if directory.VirtualAddress:
        table = pe.DIRECTORY_ENTRY_EXPORT
        count = table.struct.NumberOfFunctions
        _require(0 < count <= 65536)
        slots = [pe.get_dword_at_rva(table.struct.AddressOfFunctions + 4 * i) for i in range(count)]
        _require(None not in slots and len(table.symbols) == sum(bool(slot) for slot in slots))
        for symbol in table.symbols:
            _require(not symbol.forwarder and not (directory.VirtualAddress <= symbol.address <
                                                   directory.VirtualAddress + directory.Size),
                     "UDF_FORWARDER_DENIED")
            _require(symbol.name and symbol.address)
            exports.append(symbol.name.decode("ascii"))
    return imports, exports


def _elf(raw, allowed):
    def unpack(fmt, offset):
        return struct.unpack_from("<" + fmt, raw, offset)

    def block(offset, size):
        _require(offset + size <= len(raw))
        return raw[offset:offset + size]

    def string(table, offset):
        end = table.index(b"\0", offset)
        _require(end > offset)
        return table[offset:end].decode("ascii")

    ident, typ, cpu, version, _, ph, sh, _, eh, ps, pn, ss, sn, ni = unpack("16sHHIQQQIHHHHHH", 0)
    _require(ident[:7] == b"\x7fELF\x02\x01\x01" and (typ, cpu, version, eh, ps, ss) == (3, 62, 1, 64, 56, 64))
    _require(0 < pn <= 1024 and 0 < ni < sn and ph >= eh and sh >= eh)
    loads = []
    dynamic = None
    for i in range(pn):
        kind, flags, off, addr, _, size, mem, _ = unpack("IIQQQQQQ", ph + i * ps)
        _require(off + size <= len(raw))
        if kind == 1:
            _require(flags & 3 != 3, "UDF_RWX_DENIED")
            _require(size <= mem)
            loads.append((addr, size, off))
        if kind == 2:
            _require(dynamic is None)
            dynamic = (off, size)
    _require(loads and dynamic)

    def mapped(addr, length):
        matches = [off + addr - base for base, size, off in loads if base <= addr and addr + length <= base + size]
        _require(len(matches) == 1)
        return matches[0]

    sections = [unpack("IIQQQQIIQQ", sh + i * ss) for i in range(sn)]
    names = block(*sections[ni][4:6])
    by_name = {}
    for section in sections[1:]:
        name = string(names, section[0])
        _require(name not in by_name)
        by_name[name] = section
        if section[1] != 8:
            _require(sum(section[4:6]) <= len(raw))
        if name in {".init_array", ".fini_array", ".preinit_array", ".ctors", ".dtors"} or section[1] in (14, 15, 16):
            _require(not section[5], "UDF_CONSTRUCTOR_DENIED")
    off, size = dynamic
    _require(by_name[".dynamic"][4:6] == dynamic and size % 16 == 0)
    tags = {}
    needed = []
    for pos in range(off, off + size, 16):
        tag, value = unpack("QQ", pos)
        if not tag:
            break
        if tag == 1:
            needed.append(value)
            continue
        _require(tag not in (12, 13, 25, 26, 27, 28, 32, 33), "UDF_CONSTRUCTOR_DENIED")
        _require(tag not in (15, 22, 29, 0x7FFFFFFD, 0x7FFFFFFF, 0x6FFFFEFB, 0x6FFFFEFC)
                 and tag not in tags)
        tags[tag] = value
    else:
        raise UdfError("UDF_BINARY_MALFORMED")

    def table(name, tag):
        sec = by_name[name]
        _require(sec[3] == tags[tag] and sec[4] == mapped(sec[3], sec[5]))
        return block(*sec[4:6])

    strings = table(".dynstr", 5)
    symbols = table(".dynsym", 6)
    sym = by_name[".dynsym"]
    _require(tags[10] == len(strings) and tags[11] == sym[9] == 24 and sym[1] == 11
             and sections[sym[6]] == by_name[".dynstr"] and len(symbols) % 24 == 0
             and symbols[:24] == bytes(24))
    providers = [string(strings, n) for n in needed]
    _require(set(providers) <= {p for p, _, _ in allowed}, "UDF_PROVIDER_DENIED")
    versions = {}
    indices = None
    if 0x6FFFFFF0 in tags:
        indices = table(".gnu.version", 0x6FFFFFF0)
        _require(len(indices) == len(symbols) // 12)
    if 0x6FFFFFFE in tags:
        needs = table(".gnu.version_r", 0x6FFFFFFE)
        pos = 0
        _require(indices and 0 < tags[0x6FFFFFFF] <= len(needs) // 16)
        for _ in range(tags[0x6FFFFFFF]):
            ver, count, file, aux, step = struct.unpack_from("<HHIII", needs, pos)
            provider = string(strings, file)
            _require(ver == 1 and provider in providers and count > 0)
            cursor = pos + aux
            for _ in range(count):
                _, _, number, label, inc = struct.unpack_from("<IHHII", needs, cursor)
                _require(number > 1 and number not in versions)
                versions[number] = (provider, string(strings, label))
                cursor += inc
            pos += step
    imports, exports = [], []
    for i in range(1, len(symbols) // 24):
        name, info, other, section, _, _ = struct.unpack_from("<IBBHQQ", symbols, i * 24)
        binding, kind = info >> 4, info & 15
        _require(kind != 10, "UDF_CONSTRUCTOR_DENIED")
        if section:
            # Only visible global/weak definitions are exports. Section symbols
            # and local definitions can have an empty name in the string table.
            if binding in (1, 2) and kind != 3 and (other & 3) in (0, 3):
                exports.append(string(strings, name))
            continue
        symbol = string(strings, name)
        index = struct.unpack_from("<H", indices, i * 2)[0] & 0x7FFF if indices else 1
        if index > 1:
            provider, abi = versions[index]
        else:
            _require(len(providers) == 1, "UDF_PROVIDER_AMBIGUOUS")
            provider, abi = providers[0], ""
        imports.append((provider, symbol, abi))
    return imports, exports


def audit_binary(path: Path, profile: UdfAbiProfile | None = None) -> BinaryAudit:
    if not isinstance(profile, UdfAbiProfile):
        raise UdfError("UDF_ABI_PROFILE_MISSING")
    try:
        data = read_regular(path, 64 * 1024**2)
        if profile.platform == "windows" and data.startswith(b"MZ"):
            imports, exports = _pe(data)
        elif profile.platform == "linux" and data.startswith(b"\x7fELF"):
            imports, exports = _elf(data, profile.allowed)
        else:
            raise UdfError("UDF_BINARY_MALFORMED")
        for item in imports:
            _require(item in profile.allowed and not _FORBIDDEN.fullmatch(item[1]), "UDF_IMPORT_DENIED")
        return BinaryAudit(sha256(data).hexdigest(), tuple(imports), tuple(exports))
    except UdfError:
        raise
    except ImportError as exc:
        raise UdfError("UDF_BINARY_PARSER_UNAVAILABLE") from exc
    except Exception as exc:
        raise UdfError("UDF_BINARY_MALFORMED") from exc
